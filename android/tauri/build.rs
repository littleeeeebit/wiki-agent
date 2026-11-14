fn main() {
    // NDK 27 defaults to 4 KB; Android's 16 KB devices require aligned ELF segments too.
    println!("cargo:rustc-link-arg=-Wl,-z,max-page-size=16384");
    tauri_build::build();
}
