#![forbid(unsafe_code)]
//! Framed UTF-8 desktop worker channel. No raw file contents or command strings.
use serde::{Serialize, de::DeserializeOwned};
use shihui_core::{Error, Result};
use std::io::{Read, Write};

pub mod desktop;
pub const MAX_FRAME: usize = 1024 * 1024;

pub fn receive<T: DeserializeOwned>(input: &mut impl Read) -> Result<T> {
    let mut prefix = [0; 4];
    input.read_exact(&mut prefix).map_err(|_| Error::Protocol)?;
    let n = u32::from_le_bytes(prefix) as usize;
    if !(1..=MAX_FRAME).contains(&n) {
        return Err(Error::Protocol);
    }
    let mut data = vec![0; n];
    input.read_exact(&mut data).map_err(|_| Error::Protocol)?;
    serde_json::from_slice(&data).map_err(|_| Error::Protocol)
}

pub fn send<T: Serialize>(output: &mut impl Write, value: &T) -> Result<()> {
    let data = serde_json::to_vec(value).map_err(|_| Error::Protocol)?;
    if data.len() > MAX_FRAME {
        return Err(Error::Limit);
    }
    output
        .write_all(&(data.len() as u32).to_le_bytes())
        .and_then(|_| output.write_all(&data))
        .and_then(|_| output.flush())
        .map_err(|_| Error::Disconnected)
}

#[cfg(test)]
mod tests {
    use super::*;
    use desktop::{Action, Request, VERSION};

    #[test]
    fn oversized_or_truncated_frames_are_bounded() {
        for n in [0, 1, MAX_FRAME as u32 + 1, u32::MAX] {
            assert_eq!(
                receive::<Request>(&mut &n.to_le_bytes()[..]),
                Err(Error::Protocol)
            );
        }
        let mut frame = vec![];
        let request = Request {
            id: 7,
            action: Action::Inspect {
                image: "照片.img".into(),
                sector: 512,
            },
        };
        send(&mut frame, &request).unwrap();
        for n in 0..frame.len() {
            assert_eq!(receive::<Request>(&mut &frame[..n]), Err(Error::Protocol));
        }
        let decoded: Request = receive(&mut frame.as_slice()).unwrap();
        assert_eq!(decoded.id, 7);
        assert!(matches!(
            decoded.action,
            Action::Inspect { sector: 512, .. }
        ));
        assert_eq!(send(&mut vec![], &"x".repeat(MAX_FRAME)), Err(Error::Limit));
    }

    #[test]
    fn malformed_utf8_unknown_and_duplicate_fields_are_rejected() {
        for bytes in [
            b"\xff".as_slice(),
            br#"{"id":0,"action":{"op":"close"}}"#,
            br#"{"id":0,"id":1,"action":{"op":"hello","version":2}}"#,
            br#"{"id":0,"action":{"op":"hello","version":2,"extra":true}}"#,
            br#"{"id":-1,"action":{"op":"cancel"}}"#,
        ] {
            let mut frame = (bytes.len() as u32).to_le_bytes().to_vec();
            frame.extend(bytes);
            assert_eq!(
                receive::<Request>(&mut frame.as_slice()),
                Err(Error::Protocol)
            );
        }
        let mut ok = vec![];
        send(
            &mut ok,
            &Request {
                id: 0,
                action: Action::Hello { version: VERSION },
            },
        )
        .unwrap();
        assert!(receive::<Request>(&mut ok.as_slice()).is_ok());
    }
}
