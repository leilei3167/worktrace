use std::future::{Future, poll_fn};
use std::io;
use std::path::PathBuf;
use std::pin::pin;
use std::sync::{Arc, Mutex};
use std::task::Poll;
use std::time::{Duration, Instant};

use chrono::Utc;
use serde_json::{Value, json};
use tokio::sync::{mpsc, oneshot};
use tokio::task::{AbortHandle, JoinHandle};

use crate::capture::SharedPause;
use crate::config::GitPolicy;
use crate::git_import;
use crate::storage::WriteLease;

#[derive(Default)]
struct Stats {
    last_run_at: Option<String>,
    last_error: Option<&'static str>,
    error_count: u64,
    commits_inserted: u64,
}

type SyncReply = oneshot::Sender<io::Result<Option<usize>>>;

#[derive(Clone)]
pub(crate) struct GitWatch {
    stats: Arc<Mutex<Stats>>,
    task: AbortHandle,
    poll_every: Duration,
    sync: mpsc::Sender<SyncReply>,
}

impl GitWatch {
    pub(crate) fn start(
        repo: PathBuf,
        lease: Arc<WriteLease>,
        policy: GitPolicy,
        pause: SharedPause,
    ) -> (Self, JoinHandle<()>) {
        let poll_every = policy.poll_every;
        let stats = Arc::new(Mutex::new(Stats::default()));
        let status = stats.clone();
        let (sync, mut pending) = mpsc::channel::<SyncReply>(1);
        let task = tokio::spawn(async move {
            let mut timer = tokio::time::interval(poll_every);
            timer.set_missed_tick_behavior(tokio::time::MissedTickBehavior::Skip);
            loop {
                let reply = tokio::select! {
                    _ = timer.tick() => None,
                    next = pending.recv() => match next {
                        Some(reply) if reply.is_closed() => continue,
                        Some(reply) => Some(reply),
                        None => break,
                    },
                };
                let writer = lease.clone();
                let result = poll_once(
                    pause.clone(),
                    Instant::now,
                    || {
                        git_import::read_history(
                            &repo,
                            policy.authors.iter().map(String::as_str),
                            &policy.privacy,
                        )
                    },
                    move |history| history.store(&writer),
                )
                .await;
                let mut state = status
                    .lock()
                    .expect("Git watch statistics lock is not poisoned");
                match &result {
                    Ok(Some(inserted)) => {
                        state.commits_inserted += *inserted as u64;
                        state.last_run_at = Some(Utc::now().to_rfc3339());
                        state.last_error = None;
                    }
                    Ok(None) => (),
                    Err(_) => {
                        state.last_run_at = Some(Utc::now().to_rfc3339());
                        state.error_count += 1;
                        state.last_error =
                            Some("Git history could not be read or written to the isolated copy");
                    }
                }
                if let Some(reply) = reply {
                    let _ = reply.send(result);
                }
            }
        });
        (
            Self {
                stats,
                task: task.abort_handle(),
                poll_every,
                sync,
            },
            task,
        )
    }

    pub(crate) async fn sync_now(&self) -> io::Result<Option<usize>> {
        let (reply, result) = oneshot::channel();
        self.sync
            .try_send(reply)
            .map_err(|_| io::Error::other("Git capture is busy or unavailable"))?;
        result
            .await
            .map_err(|_| io::Error::other("Git capture stopped before it could sync"))?
    }

    pub(crate) fn status(&self) -> Value {
        let stats = self
            .stats
            .lock()
            .expect("Git watch statistics lock is not poisoned");
        json!({
            "name": "git_commits", "enabled": true, "running": !self.task.is_finished(),
            "poll_interval_sec": self.poll_every.as_secs(), "last_run_at": stats.last_run_at,
            "last_error": stats.last_error, "error_count": stats.error_count, "commits_inserted": stats.commits_inserted,
        })
    }
}

async fn poll_once<T: Send + 'static, F: Future<Output = io::Result<T>>>(
    pause: SharedPause,
    clock: impl Fn() -> Instant + Send + 'static,
    read: impl FnOnce() -> F,
    write: impl FnOnce(T) -> io::Result<usize> + Send + 'static,
) -> io::Result<Option<usize>> {
    let mut state = pause.lock().await;
    let Some(generation) = state.active_generation(clock()) else {
        return Ok(None);
    };
    // Start the read under the same lock as pause; do not keep it locked across disk/Git I/O.
    let mut reading = pin!(read());
    let start = poll_fn(|context| Poll::Ready(reading.as_mut().poll(context))).await;
    drop(state);
    let result = match start {
        Poll::Pending => reading.await,
        Poll::Ready(result) => result,
    };
    tokio::task::spawn_blocking(move || {
        let mut state = pause.blocking_lock();
        if state.active_generation(clock()) != Some(generation) {
            return Ok(None);
        }
        // Keep the boundary locked through the transaction, so pause cannot race a commit.
        result.and_then(write).map(Some)
    })
    .await
    .map_err(|_| io::Error::other("The isolated Git writer stopped unexpectedly"))?
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::sync::atomic::{AtomicU64, Ordering};
    use tokio::sync::oneshot;

    #[tokio::test]
    async fn a_paused_tick_does_not_call_the_reader() {
        let clock = Instant::now();
        let pause = SharedPause::default();
        pause
            .lock()
            .await
            .set(Some(Duration::from_millis(20)), clock, Utc::now());
        let result = poll_once(
            pause,
            move || clock + Duration::from_millis(10),
            || -> std::future::Ready<io::Result<()>> { panic!("paused collection must not begin") },
            |()| panic!("paused collection must not write"),
        )
        .await
        .unwrap();
        assert_eq!(result, None);
    }

    #[tokio::test]
    async fn a_pause_boundary_invalidates_an_in_flight_read_after_expiry_or_resume() {
        for manual_resume in [false, true] {
            let clock = Instant::now();
            let offset = Arc::new(AtomicU64::new(0));
            let pause = SharedPause::default();
            let ticks = offset.clone();
            let (started, reading) = oneshot::channel();
            let (finish, complete) = oneshot::channel();
            let read = tokio::spawn(poll_once(
                pause.clone(),
                move || clock + Duration::from_millis(ticks.load(Ordering::SeqCst)),
                || async move {
                    started.send(()).unwrap();
                    complete.await.unwrap();
                    Ok(23)
                },
                |_| panic!("a stale Git read cannot be written"),
            ));
            reading.await.unwrap();
            {
                let mut state = pause.lock().await;
                state.set(
                    Some(Duration::from_millis(2)),
                    clock + Duration::from_millis(1),
                    Utc::now(),
                );
                if manual_resume {
                    state.set(None, clock + Duration::from_millis(2), Utc::now());
                }
            }
            offset.store(4, Ordering::SeqCst);
            finish.send(()).unwrap();
            assert_eq!(read.await.unwrap().unwrap(), None);
            assert_eq!(
                poll_once(
                    pause,
                    Instant::now,
                    || async { Ok(5) },
                    |value| Ok(value + 1)
                )
                .await
                .unwrap(),
                Some(6)
            );
        }
    }
}
