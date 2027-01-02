use std::process::Command;

#[test]
fn refuses_to_start_without_an_explicit_data_dir_and_port() {
    let output = Command::new(env!("CARGO_BIN_EXE_WorkTrace"))
        .arg("--headless")
        .output()
        .expect("launch native executable");

    assert!(!output.status.success());
    let stderr = String::from_utf8_lossy(&output.stderr);
    assert!(stderr.contains("--data-dir"), "{stderr}");
    assert!(stderr.contains("--port"), "{stderr}");
}

#[test]
fn tray_requires_an_isolated_directory_and_port_and_cannot_capture_or_write() {
    let run = |args: &[&str]| {
        Command::new(env!("CARGO_BIN_EXE_WorkTrace"))
            .args(args)
            .output()
            .expect("launch native executable")
    };

    let missing = run(&["--tray"]);
    assert!(!missing.status.success());
    let stderr = String::from_utf8_lossy(&missing.stderr);
    assert!(stderr.contains("--data-dir"), "{stderr}");
    assert!(stderr.contains("--port"), "{stderr}");

    for option in [
        &["--capture-process", "notepad.exe"][..],
        &["--write-copy"][..],
    ] {
        let mut args = vec!["--tray", "--data-dir", ".", "--port", "0"];
        args.extend_from_slice(option);
        let prohibited = run(&args);
        assert!(!prohibited.status.success());
        let stderr = String::from_utf8_lossy(&prohibited.stderr);
        assert!(
            stderr.contains("--tray") && stderr.contains(option[0]),
            "{stderr}"
        );
    }
}

#[cfg(windows)]
#[test]
fn scheduled_reports_require_headless_writes_and_reject_capture() {
    for (mode, flags, reason) in [
        ("--headless", &[][..], "--write-copy"),
        ("--tray", &[][..], "--headless"),
        (
            "--headless",
            &["--write-copy", "--capture-process", "notepad.exe"][..],
            "--capture-process",
        ),
        (
            "--headless",
            &["--write-copy", "--watch-git", "missing-test-repository"][..],
            "--watch-git",
        ),
    ] {
        let output = Command::new(env!("CARGO_BIN_EXE_WorkTrace"))
            .args([
                mode,
                "--data-dir",
                "missing-auto-report-test-copy",
                "--port",
                "0",
                "--auto-daily-report",
            ])
            .args(flags)
            .output()
            .expect("launch native executable");
        assert!(!output.status.success());
        let stderr = String::from_utf8_lossy(&output.stderr);
        assert!(
            stderr.contains("--auto-daily-report") && stderr.contains(reason),
            "{stderr}"
        );
    }
}
