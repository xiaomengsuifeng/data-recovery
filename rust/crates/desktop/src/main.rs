#![cfg_attr(windows, windows_subsystem = "windows")]
#[cfg(windows)]
mod bridge;
#[cfg(windows)]
mod window;
fn main() {
    #[cfg(windows)]
    window::run();
    #[cfg(not(windows))]
    eprintln!("The desktop prototype requires Windows.");
}
