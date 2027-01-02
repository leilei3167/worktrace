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
