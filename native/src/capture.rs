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

#[derive(Default)]
pub(crate) struct PauseState {
    active: Option<Pause>,
    generation: u64,
}

impl PauseState {
    pub(crate) fn set(&mut self, duration: Option<Duration>, clock: Instant, utc: DateTime<Utc>) {
        self.generation = self.generation.wrapping_add(1);
        self.active = duration.map(|duration| Pause {
            deadline: clock + duration,
            until: utc + duration,
        });
    }

    fn until(&mut self, clock: Instant) -> Option<DateTime<Utc>> {
        if self
            .active
            .as_ref()
            .is_some_and(|pause| clock >= pause.deadline)
        {
            self.active = None;
        }
        self.active.as_ref().map(|pause| pause.until)
    }

    pub(crate) fn active_generation(&mut self, clock: Instant) -> Option<u64> {
        self.until(clock).is_none().then_some(self.generation)
    }
}

pub(crate) type SharedPause = Arc<Mutex<PauseState>>;

pub(crate) async fn set_pause(pause: &SharedPause, duration: Option<Duration>) -> Value {
    let mut state = pause.lock().await;
    state.set(duration, Instant::now(), Utc::now());
    json!({
        "privacy_paused": state.active.is_some(),
        "paused_until": state.active.as_ref().map(|pause| pause.until.to_rfc3339()),
    })
}

pub(crate) async fn is_paused(pause: &SharedPause) -> bool {
    pause.lock().await.until(Instant::now()).is_some()
}

struct Sampler {
    db: Connection,
    gate: WindowGate,
    pause_generation: u64,
    captures: u64,
    database_error: bool,
    _lease: Arc<WriteLease>,
}

#[derive(Clone)]
pub struct WindowCapture {
    sampler: Arc<Mutex<Sampler>>,
    pause: SharedPause,
}

impl WindowCapture {
    pub fn start(
        db: Connection,
        lease: Arc<WriteLease>,
        allowed: Vec<String>,
        policy: WindowPolicy,
        pause: SharedPause,
    ) -> (Self, JoinHandle<()>) {
        let poll_every = policy.poll_every;
        let controller = Self {
            sampler: Arc::new(Mutex::new(Sampler {
                db,
                gate: WindowGate::new(allowed, policy.privacy, policy.afk_after, policy.max_gap),
                pause_generation: 0,
                captures: 0,
                database_error: false,
                _lease: lease,
            })),
            pause,
        };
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
        let mut pause = self.pause.blocking_lock();
        let mut state = self.sampler.blocking_lock();
        let paused = pause.until(Instant::now()).is_some();
        if state.pause_generation != pause.generation {
            state.gate.interrupt();
            state.pause_generation = pause.generation;
        }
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

    pub async fn collector_status(&self) -> Value {
        let state = self.sampler.lock().await;
        json!({
            "name": "window", "enabled": true, "running": true,
            "captures_count": state.captures,
            "last_error": state.database_error.then_some("Window activity could not be written"),
        })
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn expiry_does_not_erase_the_pause_boundary() {
        let tick = Instant::now();
        let calendar = DateTime::UNIX_EPOCH;
        let mut pause = PauseState::default();
        let duration = Duration::from_secs(30);
        pause.set(Some(duration), tick, calendar);
        let generation = pause.generation;
        assert_eq!(pause.until(tick), Some(calendar + duration));
        assert_eq!(pause.until(tick + duration), None);
        assert_eq!(pause.generation, generation);
        pause.set(None, tick + duration, calendar + duration);
        assert_ne!(pause.generation, generation);
    }
}
