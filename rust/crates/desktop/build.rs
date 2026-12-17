fn main() {
    // Win32 v6 provides native cue banners, themed controls and UI Automation.
    if std::env::var("CARGO_CFG_TARGET_ENV").as_deref() == Ok("msvc") {
        println!("cargo:rustc-link-arg-bin=shihui=/MANIFEST:EMBED");
        println!(
            "cargo:rustc-link-arg-bin=shihui=/MANIFESTDEPENDENCY:type='win32' name='Microsoft.Windows.Common-Controls' version='6.0.0.0' processorArchitecture='*' publicKeyToken='6595b64144ccf1df' language='*'"
        );
    }
}
