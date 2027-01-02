use std::io;
use std::path::Path;
use std::time::{Duration, Instant};

use serde::{Deserialize, de::DeserializeOwned};
use serde_json::{Map, Value};

use crate::{
    privacy::{PrivacyConfig, PrivacyGuard},
    settings_file,
};

pub struct LegacyConfig {
    raw: Map<String, Value>,
}

pub struct WindowPolicy {
    pub enabled: bool,
    pub poll_every: Duration,
    pub afk_after: Duration,
    pub max_gap: Duration,
    pub privacy: PrivacyGuard,
}

#[derive(Default, Deserialize)]
#[serde(default)]
pub struct ReportTemplates {
    pub report_prompt: String,
    pub weekly_report_prompt: String,
}

#[derive(Default, Deserialize)]
#[serde(default)]
pub struct ReportModelConfig {
    pub enabled: bool,
    pub base_url: String,
    pub model: String,
    pub api_key: String,
}

#[cfg(windows)]
#[derive(Deserialize)]
#[serde(default)]
pub struct AutoDailyReportConfig {
    #[serde(rename = "auto_daily_report_enabled")]
    pub enabled: bool,
    #[serde(rename = "auto_daily_report_time")]
    pub time: String,
}

#[cfg(windows)]
impl Default for AutoDailyReportConfig {
    fn default() -> Self {
        Self {
            enabled: true,
            time: "20:00".to_owned(),
        }
    }
}

impl LegacyConfig {
    pub fn from_directory(data_dir: &Path) -> io::Result<Self> {
        let directory = data_dir.canonicalize()?;
        if !directory.is_dir() {
            return Err(io::ErrorKind::NotADirectory.into());
        }
        let Value::Object(raw) = settings_file::read_directory(&directory)? else {
            return Err(invalid_config("Configuration must be a valid JSON object"));
        };
        Ok(Self { raw })
    }

    pub fn report_templates(&self) -> io::Result<ReportTemplates> {
        self.section("llm")
            .map_err(|_| invalid_config("Invalid report configuration"))
    }

    pub fn report_model(&self) -> io::Result<ReportModelConfig> {
        self.section("llm")
            .map_err(|_| invalid_config("Invalid report configuration"))
    }

    #[cfg(windows)]
    pub fn auto_daily_report(&self) -> io::Result<AutoDailyReportConfig> {
        self.section("llm")
            .map_err(|_| invalid_config("Invalid automatic report configuration"))
    }

    pub fn window_policy(&self) -> io::Result<WindowPolicy> {
        let collectors: LegacyCollectors = self.section("collectors")?;
        let window = collectors.window;
        if window.afk_threshold_sec.fract() != 0.0 {
            return Err(invalid_config(
                "Window idle threshold must be a whole number of seconds",
            ));
        }
        Ok(WindowPolicy {
            enabled: window.enabled,
            poll_every: seconds(window.poll_interval_sec)?.max(Duration::from_millis(200)),
            afk_after: seconds(window.afk_threshold_sec)?,
            max_gap: seconds(window.heartbeat_gap_sec)?,
            privacy: self.privacy_guard()?,
        })
    }

    pub fn privacy_guard(&self) -> io::Result<PrivacyGuard> {
        self.section::<PrivacyConfig>("privacy")?
            .compile()
            .map_err(|message| io::Error::new(io::ErrorKind::InvalidData, message))
    }

    pub fn git_author_filters(&self) -> io::Result<Vec<&str>> {
        let error = || {
            invalid_config(
                "Set collectors.git_commits.author_filter explicitly (use * for all authors)",
            )
        };
        let author = self
            .raw
            .get("collectors")
            .and_then(|value| value.get("git_commits"))
            .and_then(|value| value.get("author_filter"))
            .and_then(Value::as_str)
            .ok_or_else(error)?
            .trim();
        if author == "*" {
            return Ok(Vec::new());
        }
        let filters: Vec<_> = author
            .split(',')
            .map(str::trim)
            .filter(|value| !value.is_empty())
            .collect();
        if filters.is_empty() || filters.iter().any(|filter| filter.contains('\0')) {
            return Err(error());
        }
        Ok(filters)
    }

    fn section<T: DeserializeOwned + Default>(&self, name: &str) -> io::Result<T> {
        self.raw.get(name).map_or_else(
            || Ok(T::default()),
            |value| {
                let invalid = || {
                    io::Error::new(
                        io::ErrorKind::InvalidData,
                        format!("Invalid {name} settings"),
                    )
                };
                if !value.is_object() {
                    return Err(invalid());
                }
                T::deserialize(value).map_err(|_| invalid())
            },
        )
    }
}

fn invalid_config(message: &'static str) -> io::Error {
    io::Error::new(io::ErrorKind::InvalidData, message)
}

fn seconds(value: f64) -> io::Result<Duration> {
    Duration::try_from_secs_f64(value)
        .ok()
        .filter(|duration| Instant::now().checked_add(*duration).is_some())
        .ok_or_else(|| invalid_config("Window collector duration is out of range"))
}

#[derive(Default, Deserialize)]
#[serde(default)]
struct LegacyCollectors {
    window: LegacyWindow,
}

#[derive(Deserialize)]
#[serde(default)]
struct LegacyWindow {
    enabled: bool,
    poll_interval_sec: f64,
    afk_threshold_sec: f64,
    heartbeat_gap_sec: f64,
}

impl Default for LegacyWindow {
    fn default() -> Self {
        Self {
            enabled: true,
            poll_interval_sec: 2.0,
            afk_threshold_sec: 180.0,
            heartbeat_gap_sec: 30.0,
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::privacy::{BlockReason, CaptureContext};
    use std::fs;
    use std::path::PathBuf;
    use std::sync::atomic::{AtomicUsize, Ordering};

    const CONFIG_FILENAME: &str = "config.json";

    struct FixtureDir(PathBuf);

    impl FixtureDir {
        fn new() -> Self {
            static NEXT: AtomicUsize = AtomicUsize::new(0);
            let name = format!(
                "worktrace-config-{}-{}",
                std::process::id(),
                NEXT.fetch_add(1, Ordering::Relaxed)
            );
            let path = std::env::temp_dir().join(name);
            fs::create_dir(&path).unwrap();
            Self(path)
        }

        fn config(&self, json: &str) {
            fs::write(self.0.join("config.json"), json).unwrap();
        }
    }

    impl Drop for FixtureDir {
        fn drop(&mut self) {
            let _ = fs::remove_file(self.0.join("config.json"));
            let _ = fs::remove_dir(&self.0);
        }
    }

    #[test]
    fn loads_the_legacy_window_policy_without_rewriting_the_copy() {
        let dir = FixtureDir::new();
        let original = r#"{
            "collectors": {"window": {"enabled": false, "poll_interval_sec": 0.05,
                "afk_threshold_sec": 35, "heartbeat_gap_sec": 12.5}},
            "privacy": {"blacklisted_processes": ["Synthetic.exe"]},
            "future_settings": {"revision": 7}
        }"#;
        dir.config(original);

        let cfg = LegacyConfig::from_directory(&dir.0).unwrap();
        let policy = cfg.window_policy().unwrap();

        assert!(!policy.enabled);
        assert_eq!(policy.poll_every, Duration::from_millis(200));
        assert_eq!(policy.afk_after, Duration::from_secs(35));
        assert_eq!(policy.max_gap, Duration::from_millis(12_500));
        assert_eq!(
            policy.privacy.blocked_reason(CaptureContext {
                process_name: "synthetic.exe",
                ..CaptureContext::default()
            }),
            Some(BlockReason::Process),
        );
        assert_eq!(cfg.raw["future_settings"]["revision"], 7);
        assert_eq!(
            fs::read_to_string(dir.0.join("config.json")).unwrap(),
            original
        );
    }

    #[test]
    fn rejects_fractional_legacy_idle_threshold() {
        let dir = FixtureDir::new();
        dir.config(r#"{"collectors":{"window":{"afk_threshold_sec":2.5}}}"#);

        let outcome = LegacyConfig::from_directory(&dir.0)
            .unwrap()
            .window_policy();

        assert!(matches!(outcome, Err(e) if e.kind() == io::ErrorKind::InvalidData));
    }

    #[test]
    fn missing_settings_use_legacy_defaults_without_creating_a_file() {
        let dir = FixtureDir::new();

        let policy = LegacyConfig::from_directory(&dir.0)
            .unwrap()
            .window_policy()
            .unwrap();

        assert!(policy.enabled);
        assert_eq!(policy.poll_every, Duration::from_secs(2));
        assert_eq!(policy.afk_after, Duration::from_secs(180));
        assert_eq!(policy.max_gap, Duration::from_secs(30));
        assert_eq!(
            policy.privacy.blocked_reason(CaptureContext {
                process_name: "credentialuibroker.exe",
                ..CaptureContext::default()
            }),
            Some(BlockReason::Process),
        );
        assert!(!dir.0.join(CONFIG_FILENAME).exists());
    }

    #[test]
    fn malformed_window_or_privacy_settings_cannot_return_an_enabled_policy() {
        let dir = FixtureDir::new();
        for malformed in [
            r#"[]"#,
            r#"{"collectors":{"window":null}}"#,
            r#"{"collectors":{"window":{"enabled":1}}}"#,
            r#"{"collectors":{"window":{"poll_interval_sec":-2}}}"#,
            r#"{"collectors":{"window":{"heartbeat_gap_sec":1e20}}}"#,
            r#"{"privacy":{"blacklisted_processes":null}}"#,
        ] {
            dir.config(malformed);
            let outcome = LegacyConfig::from_directory(&dir.0).and_then(|cfg| cfg.window_policy());

            assert!(matches!(outcome, Err(e) if e.kind() == io::ErrorKind::InvalidData));
        }
    }

    #[test]
    fn rejects_a_positional_privacy_configuration_instead_of_disabling_defaults() {
        let dir = FixtureDir::new();
        dir.config(r#"{"privacy":[[],[],[],false,[]]}"#);

        let outcome = LegacyConfig::from_directory(&dir.0).and_then(|cfg| cfg.window_policy());
        assert!(matches!(outcome, Err(e) if e.kind() == io::ErrorKind::InvalidData));
    }

    #[test]
    fn incompatible_redaction_settings_prevent_window_policy_from_enabling_collection() {
        let dir = FixtureDir::new();
        dir.config(r#"{"privacy":{"redaction_rules":[{"name":"synthetic","pattern":"(?<=needle)entry"}]}}"#);

        let outcome = LegacyConfig::from_directory(&dir.0).and_then(|cfg| cfg.window_policy());
        assert!(matches!(outcome, Err(e) if e.kind() == io::ErrorKind::InvalidData));
    }

    #[cfg(windows)]
    #[test]
    fn rejects_a_hard_link_to_a_configuration_in_another_directory() {
        let copy = FixtureDir::new();
        let outside = FixtureDir::new();
        outside.config("{}");
        fs::hard_link(
            outside.0.join(CONFIG_FILENAME),
            copy.0.join(CONFIG_FILENAME),
        )
        .unwrap();

        let outcome = LegacyConfig::from_directory(&copy.0);

        assert!(matches!(outcome, Err(e) if e.kind() == io::ErrorKind::PermissionDenied));
    }

    #[cfg(windows)]
    #[test]
    fn rejects_a_link_to_a_configuration_in_another_directory() {
        use std::os::windows::fs::symlink_file;

        let copy = FixtureDir::new();
        let outside = FixtureDir::new();
        outside.config("{}");
        match symlink_file(
            outside.0.join(CONFIG_FILENAME),
            copy.0.join(CONFIG_FILENAME),
        ) {
            Ok(()) => {}
            Err(error) if error.raw_os_error() == Some(1314) => {
                eprintln!("Configuration link check skipped: Windows denied symlink creation");
                return;
            }
            Err(error) => panic!("Cannot create configuration link fixture: {error}"),
        }

        let outcome = LegacyConfig::from_directory(&copy.0);

        assert!(matches!(outcome, Err(e) if e.kind() == io::ErrorKind::PermissionDenied));
    }
}
