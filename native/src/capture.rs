use std::sync::Arc;
use std::time::{Duration, Instant};

use chrono::{DateTime, Local, Utc};
use rusqlite::Connection;
use serde_json::{Value, json};
use tokio::sync::Mutex;
use tokio::task::JoinHandle;

use crate::config::WindowPolicy;
use crate::platform;
use crate::storage::WriteLease;
use crate::window_gate::WindowGate;

struct Pause {
    deadline: Instant,
    until: DateTime<Utc>,
}

struct Sampler {
    db: Connection,
    gate: WindowGate,
    pause: Option<Pause>,
    captures: u64,
    database_error: bool,
    _lease: Arc<WriteLease>,
}

impl Sampler {
    fn active_pause(&mut self) -> Option<&Pause> {
        if self
            .pause
            .as_ref()
            .is_some_and(|pause| Instant::now() >= pause.deadline)
        {
            self.pause = None;
        }
        self.pause.as_ref()
    }
}

#[derive(Clone)]
pub struct WindowCapture(Arc<Mutex<Sampler>>);

impl WindowCapture {
    pub fn start(
        db: Connection,
        lease: Arc<WriteLease>,
        allowed: Vec<String>,
        policy: WindowPolicy,
    ) -> (Self, JoinHandle<()>) {
        let poll_every = policy.poll_every;
        let controller = Self(Arc::new(Mutex::new(Sampler {
            db,
            gate: WindowGate::new(
                allowed,
                policy.denied_processes,
                policy.afk_after,
                policy.max_gap,
            ),
            pause: None,
            captures: 0,
            database_error: false,
            _lease: lease,
        })));
        let polling = controller.clone();
        let task = tokio::spawn(async move {
            let mut timer = tokio::time::interval(poll_every);
            timer.set_missed_tick_behavior(tokio::time::MissedTickBehavior::Skip);
            loop {
                timer.tick().await;
                let polling = polling.clone();
                if tokio::task::spawn_blocking(move || polling.poll())
                    .await
                    .is_err()
                {
                    break;
                }
            }
        });
        (controller, task)
    }

    fn poll(&self) {
        let mut state = self.0.blocking_lock();
        let paused = state.active_pause().is_some();
        let Sampler {
            gate,
            db,
            captures,
            database_error,
            ..
        } = &mut *state;
        match gate.tick(
            db,
            Local::now().fixed_offset(),
            paused,
            platform::foreground_process,
        ) {
            Ok(recorded) => {
                *database_error = false;
                *captures += u64::from(recorded.is_some());
            }
            Err(_) => *database_error = true,
        }
    }

    pub async fn set_pause(&self, duration: Option<Duration>) -> Value {
        let mut state = self.0.lock().await;
        state.gate.interrupt();
        state.pause = duration.map(|duration| Pause {
            deadline: Instant::now() + duration,
            until: Utc::now() + duration,
        });
        json!({
            "privacy_paused": state.pause.is_some(),
            "paused_until": state.pause.as_ref().map(|pause| pause.until.to_rfc3339()),
        })
    }

    pub async fn status(&self) -> Value {
        let mut state = self.0.lock().await;
        let privacy_paused = state.active_pause().is_some();
        json!({
            "privacy_paused": privacy_paused,
            "collectors": {
                "window": {
                    "name": "window", "enabled": true, "running": true,
                    "captures_count": state.captures,
                    "last_error": state.database_error.then_some("Window activity could not be written"),
                }
            }
        })
    }
}
