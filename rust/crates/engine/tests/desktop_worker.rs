use shihui_core::Error;
use shihui_protocol::{
    desktop::{Action, Event, Request, VERSION},
    receive, send,
};
use std::process::{Command, Stdio};

#[test]
fn burst_and_stale_cancellation_do_not_kill_worker() {
    let mut child = Command::new(env!("CARGO_BIN_EXE_recovery"))
        .arg("--desktop-worker")
        .stdin(Stdio::piped())
        .stdout(Stdio::piped())
        .spawn()
        .unwrap();
    let mut input = child.stdin.take().unwrap();
    let mut output = child.stdout.take().unwrap();
    let mut request = |id, action| send(&mut input, &Request { id, action }).unwrap();
    request(0, Action::Hello { version: VERSION });
    assert_eq!(receive::<Event>(&mut output).unwrap().id, 0);
    for id in 1..=24 {
        request(id, Action::Preview { row: 1 });
        if id > 1 {
            request(id - 1, Action::Cancel);
        }
    }
    let mut outstanding = (1..=24).collect::<std::collections::BTreeSet<_>>();
    for _ in 1..=24 {
        let reply = receive::<Event>(&mut output).unwrap();
        assert!(reply.done);
        assert!(outstanding.remove(&reply.id));
        if reply.error == Some(Error::Busy) {
            assert!(reply.id > 8);
            continue;
        }
        assert!(matches!(
            reply.error,
            Some(Error::InvalidSession | Error::Cancelled)
        ));
    }
    request(1, Action::Cancel);
    request(25, Action::Preview { row: 2 });
    let last = receive::<Event>(&mut output).unwrap();
    assert_eq!((last.id, last.error), (25, Some(Error::InvalidSession)));
    drop(input);
    assert!(child.wait().unwrap().success());
}
