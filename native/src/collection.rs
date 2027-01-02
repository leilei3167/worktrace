use std::time::Duration;

use serde_json::{Map, Value, json};

use crate::capture::{SharedPause, WindowCapture, is_paused, set_pause};
use crate::git_watch::GitWatch;

#[derive(Clone)]
pub(crate) struct Collection {
    pub pause: SharedPause,
    pub window: Option<WindowCapture>,
    pub git: Option<GitWatch>,
}

impl Collection {
    pub(crate) fn running(&self) -> bool {
        self.window.is_some() || self.git.is_some()
    }

    pub(crate) async fn set_pause(&self, duration: Option<Duration>) -> Option<Value> {
        if !self.running() {
            return None;
        }
        Some(set_pause(&self.pause, duration).await)
    }

    pub(crate) async fn status(&self) -> Value {
        let mut collectors = Map::new();
        if let Some(window) = &self.window {
            collectors.insert("window".into(), window.collector_status().await);
        }
        if let Some(git) = &self.git {
            collectors.insert("git_commits".into(), git.status());
        }
        let paused = if self.running() {
            Some(is_paused(&self.pause).await)
        } else {
            None
        };
        json!({"collectors": collectors, "privacy_paused": paused})
    }
}
