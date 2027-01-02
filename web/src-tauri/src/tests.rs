use super::*;
use tauri::Listener;

#[test]
fn prepared_version_reads_preserve_the_native_cache_offline() {
    let server = TcpListener::bind("127.0.0.1:0").unwrap();
    let endpoint = format!("http://{}/release.json", server.local_addr().unwrap());
    let serving = thread::spawn(move || {
        let (mut stream, _) = server.accept().unwrap();
        let mut request = [0; 4096];
        assert!(stream.read(&mut request).unwrap() > 0);
        let body = serde_json::json!({
            "version": "9.0.1", "notes": "Synthetic cache fixture",
            "platforms": {"windows-x86_64": {
                "url": "https://example.invalid/fixture.exe", "signature": "fixture"
            }}
        }).to_string();
        write!(stream, "HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nContent-Length: {}\r\nConnection: close\r\n\r\n{}", body.len(), body).unwrap();
    });
    let mut context = tauri::generate_context!();
    context.config_mut().plugins.0.insert("updater".into(), serde_json::json!({"pubkey": "fixture"}));
    let data = std::env::temp_dir().join(format!("wiki-agent-cache-{}-{}", std::process::id(),
        std::time::SystemTime::now().duration_since(std::time::UNIX_EPOCH).unwrap().as_nanos()));
    std::fs::create_dir(&data).unwrap();
    // A file blocks recovery-record creation, so matching installation fails before any installer runs.
    std::fs::write(data.join("raw"), b"fixture").unwrap();
    let app = tauri::Builder::default().any_thread()
        .plugin(tauri_plugin_updater::Builder::new().build())
        .manage(PreparedUpdate::default())
        .manage(Layout { root: data.clone(), data: data.clone() })
        .build(context).unwrap();
    assert_eq!(package_prepared(app.handle().clone()), None);
    let updater = app.updater_builder().no_proxy().timeout(Duration::from_secs(3))
        .endpoints(vec![endpoint.parse().unwrap()]).unwrap().build().unwrap();
    let update = tauri::async_runtime::block_on(updater.check()).unwrap().unwrap();
    serving.join().unwrap();

    // Seed synthetic bytes after metadata parsing to exercise cache notifications independently of downloads.
    let (sent, received) = std::sync::mpsc::channel();
    let reader = app.handle().clone();
    let listener = app.listen("package-prepared", move |_| {
        sent.send(package_prepared(reader.clone())).unwrap();
    });
    let mut newer = update.clone();
    replace_prepared(app.handle(), Some((update, b"fixture payload".to_vec())));
    assert_eq!(received.recv_timeout(Duration::from_secs(3)).unwrap(), Some("9.0.1".into()));
    for _ in 0..2 {
        assert_eq!(package_prepared(app.handle().clone()), Some("9.0.1".into()));
    }
    newer.version = "9.0.2".into();
    let (update, bytes) = replace_prepared(app.handle(), Some((newer, b"new fixture payload".to_vec()))).unwrap();
    assert_eq!(update.version, "9.0.1");
    assert_eq!(bytes, b"fixture payload");
    assert_eq!(received.recv_timeout(Duration::from_secs(3)).unwrap(), Some("9.0.2".into()));
    assert_eq!(package_prepared(app.handle().clone()), Some("9.0.2".into()));
    UPDATING.store(true, Ordering::SeqCst);
    let refused = tauri::async_runtime::block_on(package_install(app.handle().clone(), "9.0.2".into()));
    UPDATING.store(false, Ordering::SeqCst);
    assert_eq!(refused, Err("다른 창에서 업데이트 중이다".into()));
    assert_eq!(package_prepared(app.handle().clone()), Some("9.0.2".into()));
    assert_eq!(app.state::<PreparedUpdate>().0.lock().unwrap().as_ref().unwrap().1, b"new fixture payload");
    assert_eq!(received.try_recv(), Err(std::sync::mpsc::TryRecvError::Empty));
    for requested in ["9.0.1", "9.0.3", "", "version"] {
        assert!(tauri::async_runtime::block_on(package_install(app.handle().clone(), requested.into())).is_err());
        assert_eq!(package_prepared(app.handle().clone()), Some("9.0.2".into()));
        assert_eq!(app.state::<PreparedUpdate>().0.lock().unwrap().as_ref().unwrap().1, b"new fixture payload");
        assert_eq!(received.try_recv(), Err(std::sync::mpsc::TryRecvError::Empty));
        assert!(!UPDATING.load(Ordering::SeqCst));
    }
    let consumed = tauri::async_runtime::block_on(package_install(app.handle().clone(), "9.0.2".into()));
    assert!(consumed.unwrap_err().contains("업데이트 복구 기록을 저장하지 못했습니다"));
    assert_eq!(received.recv_timeout(Duration::from_secs(3)).unwrap(), None);
    assert_eq!(package_prepared(app.handle().clone()), None);
    assert!(!UPDATING.load(Ordering::SeqCst));
    let missing = tauri::async_runtime::block_on(package_install(app.handle().clone(), "0.0.0".into()));
    assert_eq!(missing, Err("선택한 버전의 검증된 다운로드가 없습니다. 준비된 버전을 다시 확인하세요".into()));
    assert_eq!(received.try_recv(), Err(std::sync::mpsc::TryRecvError::Empty));
    app.unlisten(listener);
    std::fs::remove_file(data.join("raw")).unwrap();
    std::fs::remove_dir(data).unwrap();
}

#[test]
fn sidecar_logs_survive_relaunch_and_rotate() {
    let dir = std::env::temp_dir().join(format!("wiki-log-test-{}", std::process::id()));
    std::fs::create_dir(&dir).unwrap();
    let path = dir.join("main.err.log");
    server_log(&path).unwrap().write_all(b"before").unwrap();
    server_log(&path).unwrap().write_all(b" after").unwrap();
    assert_eq!(std::fs::read(&path).unwrap(), b"before after");
    server_log(&path).unwrap().write_all(&vec![0; 2_000_000]).unwrap();
    assert_eq!(server_log(&path).unwrap().metadata().unwrap().len(), 0);
    assert_eq!(std::fs::metadata(dir.join("main.err.log.1")).unwrap().len(), 2_000_012);
    std::fs::remove_dir_all(dir).unwrap();
}

#[test]
fn sidecar_port_picker_skips_browser_unsafe_ports() {
    for bad in [80, 443, 5060, 5061, 6000, 6665, 6669, 6697, 10080] {
        assert!(is_browser_unsafe_port(bad), "port {bad} must be blocked");
    }
    for ok in [17660, 48251, 5062, 10081] {
        assert!(!is_browser_unsafe_port(ok), "port {ok} must be allowed");
    }
    let picked = free_browser_safe_port().unwrap();
    assert!(!is_browser_unsafe_port(picked));
}
