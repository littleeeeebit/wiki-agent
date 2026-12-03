use super::*;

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
    let app = tauri::Builder::default().any_thread()
        .plugin(tauri_plugin_updater::Builder::new().build())
        .manage(PreparedUpdate::default())
        .build(context).unwrap();
    assert_eq!(package_prepared(app.handle().clone()), None);
    let updater = app.updater_builder().no_proxy().timeout(Duration::from_secs(3))
        .endpoints(vec![endpoint.parse().unwrap()]).unwrap().build().unwrap();
    let update = tauri::async_runtime::block_on(updater.check()).unwrap().unwrap();
    serving.join().unwrap();

    // Seed synthetic bytes after metadata parsing to exercise the reader independently of downloads.
    app.state::<PreparedUpdate>().0.lock().unwrap().replace((update, b"fixture payload".to_vec()));
    for _ in 0..2 {
        assert_eq!(package_prepared(app.handle().clone()), Some("9.0.1".into()));
    }
    let (update, bytes) = app.state::<PreparedUpdate>().0.lock().unwrap().take().unwrap();
    assert_eq!(update.version, "9.0.1");
    assert_eq!(bytes, b"fixture payload");
    assert_eq!(package_prepared(app.handle().clone()), None);
}
