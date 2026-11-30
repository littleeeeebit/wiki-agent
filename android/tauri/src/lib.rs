#[tauri::mobile_entry_point]
pub fn run() {
    let mut context = tauri::generate_context!();
    // Android uses the manifest drawable, not the desktop window icon.
    context.set_default_window_icon(None);
    tauri::Builder::default()
        .setup(|app| {
            // Android attaches the existing connection controls to this managed WebView.
            tauri::WebviewWindowBuilder::new(
                app,
                "companion",
                tauri::WebviewUrl::External("about:blank".parse()?),
            )
            .build()?;
            Ok(())
        })
        .run(context)
        .expect("mobile Tauri runtime failed");
}
