use std::{borrow::Cow, net::Ipv6Addr, sync::LazyLock};

use regex::Regex;
use serde::Deserialize;
use url::{Host, Url};

const BACKSLASH: char = '\u{5c}';

struct Redaction {
    pattern: Regex,
    replacement: String,
}

static BUILTIN_REDACTIONS: LazyLock<[Redaction; 7]> = LazyLock::new(|| {
    [
        (
            r"\beyJ[A-Za-z0-9_-]{5,}\.eyJ[A-Za-z0-9_-]{5,}\.[A-Za-z0-9_-]{5,}\b",
            "[REDACTED_JWT]",
        ),
        (r"(?i)\bBearer\s+[A-Za-z0-9\-._~+/]+=*", "Bearer [REDACTED]"),
        (r"\bsk-(?:proj-|ant-)?[A-Za-z0-9_-]{16,}\b", "[REDACTED_API_KEY]"),
        (r"\b(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{20,}\b", "[REDACTED_TOKEN]"),
        (r"\bgithub_pat_[A-Za-z0-9_]{20,}\b", "[REDACTED_TOKEN]"),
        (r"\bAKIA[0-9A-Z]{16}\b", "[REDACTED_AWS_KEY]"),
        (
            r#"(?i)\b(password|passwd|pwd|secret|api_key|access_token)\s*([:=])\s*("[^"]*"|'[^']*'|[^\s,;]+)"#,
            "${1}${2}[REDACTED]",
        ),
    ]
    .map(|(pattern, replacement)| Redaction {
        pattern: Regex::new(pattern).expect("Valid built-in privacy rule"),
        replacement: replacement.to_owned(),
    })
});

#[derive(Clone, Copy, Default)]
pub struct CaptureContext<'a> {
    pub process_name: &'a str,
    pub window_title: &'a str,
    pub url: Option<&'a str>,
    pub is_password: bool,
    pub paused: bool,
}

#[derive(Debug, PartialEq, Eq)]
pub enum BlockReason {
    Paused,
    PasswordField,
    Process,
    Title,
    Domain,
    InvalidUrl,
}

#[derive(Deserialize)]
#[serde(default)]
pub struct PrivacyConfig {
    pub blacklisted_processes: Vec<String>,
    pub blacklisted_title_keywords: Vec<String>,
    pub blacklisted_domains: Vec<String>,
    pub enable_password_guard: bool,
    pub redaction_rules: Vec<RedactionRule>,
}

#[derive(Deserialize)]
pub struct RedactionRule {
    pub pattern: String,
    #[serde(default = "default_replacement")]
    pub replacement: String,
    #[serde(default = "enabled_by_default")]
    pub enabled: bool,
}

fn default_replacement() -> String {
    "[REDACTED]".to_owned()
}

fn enabled_by_default() -> bool {
    true
}

impl Default for PrivacyConfig {
    fn default() -> Self {
        Self {
            blacklisted_processes: [
                "1password.exe",
                "bitwarden.exe",
                "keepass.exe",
                "keepassxc.exe",
                "lastpass.exe",
                "enpass.exe",
                "dashlane.exe",
                "roboform.exe",
                "credentialuibroker.exe",
                "logonui.exe",
            ]
            .map(str::to_owned)
            .into(),
            blacklisted_title_keywords: [
                "inprivate",
                "incognito",
                "private browsing",
                "\u{65e0}\u{75d5}",
                "\u{9690}\u{79c1}\u{6d4f}\u{89c8}",
                "1password",
                "bitwarden",
                "keepass",
                "\u{7f51}\u{4e0a}\u{94f6}\u{884c}",
                "\u{7f51}\u{94f6}",
                "\u{652f}\u{4ed8}\u{5b9d}",
                "\u{5fae}\u{4fe1}\u{652f}\u{4ed8}",
                "password",
                "\u{5bc6}\u{7801}",
                "sign in",
                "log in",
            ]
            .map(str::to_owned)
            .into(),
            blacklisted_domains: [
                "1password.com",
                "bitwarden.com",
                "accounts.google.com",
                "login.microsoftonline.com",
            ]
            .map(str::to_owned)
            .into(),
            enable_password_guard: true,
            redaction_rules: Vec::new(),
        }
    }
}

pub struct PrivacyGuard {
    processes: Vec<String>,
    titles: Vec<String>,
    domains: Vec<Host<String>>,
    password_guard: bool,
    custom_redactions: Vec<Redaction>,
}

impl Default for PrivacyGuard {
    fn default() -> Self {
        PrivacyConfig::default()
            .compile()
            .expect("Valid default privacy settings")
    }
}

impl PrivacyConfig {
    pub fn compile(self) -> Result<PrivacyGuard, String> {
        let domains = self
            .blacklisted_domains
            .iter()
            .map(|name| name.trim())
            .filter(|name| !name.is_empty())
            .map(|name| normalize_host(name).ok_or_else(|| "Invalid privacy domain".to_owned()))
            .collect::<Result<_, _>>()?;
        let mut custom_redactions = Vec::new();
        for (index, rule) in self.redaction_rules.iter().enumerate() {
            if !rule.enabled || rule.pattern.is_empty() {
                continue;
            }
            let pattern = Regex::new(&rule.pattern).map_err(|_| {
                format!(
                    "Invalid or unsupported privacy pattern at rule {}",
                    index + 1
                )
            })?;
            let replacement = legacy_replacement(&pattern, &rule.replacement)
                .ok_or_else(|| format!("Invalid privacy replacement at rule {}", index + 1))?;
            custom_redactions.push(Redaction {
                pattern,
                replacement,
            });
        }
        Ok(PrivacyGuard {
            processes: normalized(self.blacklisted_processes),
            titles: normalized(self.blacklisted_title_keywords),
            domains,
            password_guard: self.enable_password_guard,
            custom_redactions,
        })
    }
}

impl PrivacyGuard {
    pub fn has_custom_redactions(&self) -> bool {
        !self.custom_redactions.is_empty()
    }

    pub fn redact<'a>(&self, text: &'a str) -> Cow<'a, str> {
        if text.is_empty() {
            return Cow::Borrowed(text);
        }
        let mut redacted = Cow::Borrowed(text);
        for rule in BUILTIN_REDACTIONS.iter().chain(&self.custom_redactions) {
            if let Cow::Owned(replacement) = rule.pattern.replace_all(&redacted, &rule.replacement)
            {
                redacted = Cow::Owned(replacement);
            }
        }
        redacted
    }

    pub fn blocked_reason(&self, context: CaptureContext<'_>) -> Option<BlockReason> {
        if context.paused {
            return Some(BlockReason::Paused);
        }
        if self.password_guard && context.is_password {
            return Some(BlockReason::PasswordField);
        }
        let process = context.process_name.trim().to_lowercase();
        let basename = process_basename(&process);
        if self.processes.iter().any(|denied| {
            denied == &process
                || denied == basename
                || (basename == process && process_basename(denied) == basename)
        }) {
            return Some(BlockReason::Process);
        }
        let title = context.window_title.to_lowercase();
        if self.titles.iter().any(|denied| title.contains(denied)) {
            return Some(BlockReason::Title);
        }
        let url = context.url?.trim();
        if !url.is_empty() {
            let parsed = if url.contains("://") {
                Url::parse(url)
            } else {
                Url::parse(&format!("https://{url}"))
            };
            let Ok(parsed) = parsed else {
                return Some(BlockReason::InvalidUrl);
            };
            if let Some(host) = parsed.host_str() {
                let Some(host) = normalize_host(host) else {
                    return Some(BlockReason::InvalidUrl);
                };
                if self
                    .domains
                    .iter()
                    .any(|denied| matches_host(&host, denied))
                {
                    return Some(BlockReason::Domain);
                }
            }
        }
        None
    }
}

fn normalized(values: Vec<String>) -> Vec<String> {
    values
        .iter()
        .map(|value| value.trim().to_lowercase())
        .filter(|value| !value.is_empty())
        .collect()
}

fn process_basename(name: &str) -> &str {
    name.rsplit(['/', BACKSLASH]).next().unwrap_or(name)
}

fn normalize_host(name: &str) -> Option<Host<String>> {
    let name = name.trim_end_matches('.');
    if let Ok(ip) = name.parse::<Ipv6Addr>() {
        return Some(Host::Ipv6(ip));
    }
    Host::parse(name).ok()
}

fn matches_host(host: &Host<String>, denied: &Host<String>) -> bool {
    host == denied
        || matches!((host, denied), (Host::Domain(host), Host::Domain(denied))
            if host.strip_suffix(denied).is_some_and(|prefix| prefix.ends_with('.')))
}

// Python uses backslash references; regex uses dollar references and treats backslashes literally.
fn legacy_replacement(pattern: &Regex, replacement: &str) -> Option<String> {
    let mut out = String::new();
    let mut chars = replacement.chars().peekable();
    while let Some(c) = chars.next() {
        if c != BACKSLASH {
            push_literal(&mut out, c);
            continue;
        }
        let escaped = chars.next()?;
        let literal = match escaped {
            'g' => {
                if chars.next()? != '<' {
                    return None;
                }
                let mut name = String::new();
                loop {
                    let c = chars.next()?;
                    if c == '>' {
                        break;
                    }
                    name.push(c);
                }
                let index = name.parse().ok().or_else(|| {
                    pattern
                        .capture_names()
                        .position(|capture| capture == Some(name.as_str()))
                })?;
                push_capture(&mut out, pattern, index)?;
                continue;
            }
            '0'..='9' => {
                let mut lookahead = chars.clone();
                let octal = escaped == '0'
                    || (escaped.is_digit(8)
                        && (0..2).all(|_| lookahead.next().is_some_and(|c| c.is_digit(8))));
                if octal {
                    let mut codepoint = escaped.to_digit(8)?;
                    for _ in 0..2 {
                        let Some(digit) = chars.peek().and_then(|digit| digit.to_digit(8)) else {
                            break;
                        };
                        chars.next();
                        codepoint = codepoint * 8 + digit;
                    }
                    char::from(u8::try_from(codepoint).ok()?)
                } else {
                    let mut index = escaped.to_digit(10)?;
                    if let Some(digit) = chars.peek().and_then(|digit| digit.to_digit(10)) {
                        chars.next();
                        index = index * 10 + digit;
                    }
                    push_capture(&mut out, pattern, index as usize)?;
                    continue;
                }
            }
            'a' => '\u{7}',
            'b' => '\u{8}',
            'f' => '\u{c}',
            'n' => '\n',
            'r' => '\r',
            't' => '\t',
            'v' => '\u{b}',
            BACKSLASH => BACKSLASH,
            other if other.is_ascii_alphabetic() => return None,
            other => {
                out.push(BACKSLASH);
                other
            }
        };
        push_literal(&mut out, literal);
    }
    Some(out)
}

fn push_literal(out: &mut String, c: char) {
    if c == '$' {
        out.push('$');
    }
    out.push(c);
}

fn push_capture(out: &mut String, pattern: &Regex, index: usize) -> Option<()> {
    if index >= pattern.captures_len() {
        return None;
    }
    out.push_str(&format!("${{{index}}}"));
    Some(())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn synthetic_contract_matches_legacy_guard() {
        #[derive(Deserialize)]
        struct Contract {
            privacy: PrivacyConfig,
            blocking: Vec<BlockingCase>,
            redaction: Vec<RedactionCase>,
        }

        #[derive(Deserialize)]
        struct BlockingCase {
            input: Input,
            reason: Option<String>,
        }

        #[derive(Default, Deserialize)]
        #[serde(default)]
        struct Input {
            process_name: String,
            window_title: String,
            url: Option<String>,
            is_password: bool,
        }

        #[derive(Deserialize)]
        struct RedactionCase {
            input: Vec<String>,
            expected: String,
        }

        let cases = serde_json::from_str::<Contract>(include_str!(
            "../../tests/fixtures/native_privacy_contract.json"
        ))
        .unwrap();
        let guard = cases.privacy.compile().unwrap();
        for case in cases.blocking {
            let input = case.input;
            let reason = guard
                .blocked_reason(CaptureContext {
                    process_name: &input.process_name,
                    window_title: &input.window_title,
                    url: input.url.as_deref(),
                    is_password: input.is_password,
                    paused: false,
                })
                .map(|reason| match reason {
                    BlockReason::Paused => "privacy_paused",
                    BlockReason::PasswordField => "password_field",
                    BlockReason::Process => "blacklisted_process",
                    BlockReason::Title => "blacklisted_title",
                    BlockReason::Domain => "blacklisted_domain",
                    BlockReason::InvalidUrl => "invalid_url",
                });
            assert_eq!(reason, case.reason.as_deref());
        }
        for case in cases.redaction {
            assert_eq!(guard.redact(&case.input.concat()), case.expected);
        }
    }

    #[test]
    fn invalid_custom_rules_cannot_yield_a_guard_and_do_not_expose_the_rule() {
        for (pattern, replacement) in [
            ("synthetic-rule[", "[SAFE]"),
            ("synthetic-rule", r"\g<private-label>"),
        ] {
            let config = PrivacyConfig {
                redaction_rules: vec![RedactionRule {
                    pattern: pattern.to_owned(),
                    replacement: replacement.to_owned(),
                    enabled: true,
                }],
                ..PrivacyConfig::default()
            };
            let error = config
                .compile()
                .err()
                .expect("An invalid rule must stop capture");
            assert!(!error.contains("synthetic-rule"));
            assert!(!error.contains("private-label"));
        }
    }

    #[test]
    fn builtins_redact_credentials_but_keep_surrounding_text() {
        let guard = PrivacyGuard::default();
        let input = r#"Authorization: Bearer fake.synthetic password = "sample words", keep"#;
        assert_eq!(
            guard.redact(input),
            "Authorization: Bearer [REDACTED] password=[REDACTED], keep"
        );
    }

    #[test]
    fn custom_rules_run_after_builtins_and_use_python_replacement_groups() {
        let config = PrivacyConfig {
            redaction_rules: vec![
                RedactionRule {
                    pattern: r"\[REDACTED\]".to_owned(),
                    replacement: "[FILTERED]".to_owned(),
                    enabled: true,
                },
                RedactionRule {
                    pattern: r"(?P<kind>ref)-(\d+)".to_owned(),
                    replacement: r"\g<kind>=$\2".to_owned(),
                    enabled: true,
                },
                RedactionRule {
                    pattern: "[".to_owned(),
                    replacement: "ignored".to_owned(),
                    enabled: false,
                },
            ],
            ..PrivacyConfig::default()
        };
        let guard = config.compile().unwrap();

        assert_eq!(
            guard.redact("secret=sandbox ref-42"),
            "secret=[FILTERED] ref=$42"
        );
    }

    #[test]
    fn default_password_guard_blocks_password_fields() {
        let guard = PrivacyGuard::default();

        assert_eq!(
            guard.blocked_reason(CaptureContext {
                process_name: "editor.exe",
                window_title: "Synthetic document",
                is_password: true,
                ..CaptureContext::default()
            }),
            Some(BlockReason::PasswordField),
        );
        assert_eq!(guard.blocked_reason(CaptureContext::default()), None);
    }

    #[test]
    fn default_rules_block_process_title_and_domain_in_order() {
        let guard = PrivacyGuard::default();
        let mut context = CaptureContext {
            process_name: r"C:\Demo\Bitwarden.EXE",
            window_title: "Private browsing",
            url: Some("https://vault.bitwarden.com:8443/path"),
            is_password: true,
            paused: true,
        };
        assert_eq!(guard.blocked_reason(context), Some(BlockReason::Paused));
        context.paused = false;
        assert_eq!(
            guard.blocked_reason(context),
            Some(BlockReason::PasswordField)
        );
        context.is_password = false;
        assert_eq!(guard.blocked_reason(context), Some(BlockReason::Process));
        context.process_name = "editor.exe";
        assert_eq!(guard.blocked_reason(context), Some(BlockReason::Title));
        context.window_title = "Synthetic document";
        assert_eq!(guard.blocked_reason(context), Some(BlockReason::Domain));
        context.url = Some("https://not-bitwarden.com/bitwarden.com");
        assert_eq!(guard.blocked_reason(context), None);
        context.url = Some("https://bitwarden.com.example.test/");
        assert_eq!(guard.blocked_reason(context), None);
        context.url = Some("https://[unclosed");
        assert_eq!(guard.blocked_reason(context), Some(BlockReason::InvalidUrl));
    }
}
