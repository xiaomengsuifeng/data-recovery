#![forbid(unsafe_code)]

use shihui_core::Error;
use shihui_engine::commands;
use std::{
    env,
    io::{self, Write},
    process::ExitCode,
};

fn interrupted() -> bool {
    #[cfg(windows)]
    {
        shihui_platform::interrupted()
    }
    #[cfg(not(windows))]
    {
        false
    }
}

fn write_json(data: &serde_json::Value) -> bool {
    let mut out = io::stdout().lock();
    serde_json::to_writer(&mut out, data).is_ok() && writeln!(out).is_ok() && out.flush().is_ok()
}

fn main() -> ExitCode {
    #[cfg(windows)]
    shihui_platform::watch_interrupt();
    let args = env::args_os()
        .skip(1)
        .map(|s| s.into_string())
        .collect::<std::result::Result<Vec<_>, _>>();
    let Ok(args) = args else {
        return ExitCode::from(2);
    };
    if args == ["--desktop-worker"] {
        return if shihui_engine::desktop::serve().is_ok() {
            ExitCode::SUCCESS
        } else {
            ExitCode::from(2)
        };
    }
    if args == ["--help"]
        || args == ["-h"]
        || (args.len() == 2
            && matches!(args[1].as_str(), "--help" | "-h")
            && commands::is_known(&args[0]))
    {
        println!("{}", commands::USAGE);
        return ExitCode::SUCCESS;
    }
    if args == ["--version"] {
        println!("{}", env!("CARGO_PKG_VERSION"));
        return ExitCode::SUCCESS;
    }
    let Some((cmd, rest)) = args.split_first() else {
        eprintln!("{}", commands::USAGE);
        return ExitCode::from(2);
    };
    let native = commands::is_native_format(cmd);
    let result = commands::run(cmd, rest, &interrupted, |cp| {
        eprintln!("committed {} {}", cp.sequence, cp.candidates);
        Ok(())
    });
    let (out, code) = if cmd == "inspect" {
        match result {
            Ok(report) => (
                serde_json::json!({"status":"completed","report":report}),
                0u8,
            ),
            Err(Error::Cancelled) => (serde_json::json!({"status":"cancelled"}), 130),
            Err(error) => (serde_json::json!({"status":"failed","error":error}), 2),
        }
    } else {
        match result {
            Ok(value) if native => {
                let code = shihui_engine::native::exit_code(&value);
                (value, code)
            }
            other => commands::wrap_report(other),
        }
    };
    if native && (code == 2 || code == 130) {
        eprintln!("{out}");
    }
    if !write_json(&out) {
        return ExitCode::from(2);
    }
    ExitCode::from(code)
}
