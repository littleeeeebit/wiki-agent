//! Fixed Windows hook relay. Policy decisions belong to the app that admitted this process.
use std::env;
use std::io::{self, Read, Write};
use std::net::{Ipv4Addr, SocketAddr, TcpStream};
use std::time::Duration;

const MAX_EVENT_BYTES: usize = 4_000_000;

const DENY: &str = r#"{"decision":"deny"}"#;

fn decision() -> io::Result<&'static str> {
    let mut args = env::args_os().skip(1);
    let port = args.next().and_then(|p| p.to_str()?.parse::<u16>().ok());
    let Some(port) = port.filter(|p| *p != 0 && args.next().is_none()) else {
        return Ok(DENY);
    };
    let mut event = Vec::new();
    io::stdin().take((MAX_EVENT_BYTES + 1) as u64).read_to_end(&mut event)?;
    if event.is_empty() || event.len() > MAX_EVENT_BYTES {
        return Ok(DENY);
    }
    let wait = Duration::from_secs(2);
    let destination = SocketAddr::from((Ipv4Addr::LOCALHOST, port));
    let mut stream = TcpStream::connect_timeout(&destination, wait)?;
    stream.set_read_timeout(Some(wait))?;
    stream.set_write_timeout(Some(wait))?;
    write!(stream, "POST /guard HTTP/1.0\r\nHost: 127.0.0.1:{port}\r\nContent-Type: application/json\r\nContent-Length: {}\r\n\r\n", event.len())?;
    stream.write_all(&event)?;
    let mut reply = Vec::new();
    stream.take(4097).read_to_end(&mut reply)?;
    let body = reply
        .windows(4)
        .position(|w| w == b"\r\n\r\n")
        .map(|i| &reply[i + 4..]);
    if reply.len() > 4096 || !reply.starts_with(b"HTTP/1.0 200 OK\r\n") {
        return Ok(DENY);
    }
    Ok(match body.unwrap_or_default() {
        b"true" => r#"{"decision":"allow"}"#,
        br#""cwd_mismatch""# => r#"{"decision":"deny","reason":"cwd_mismatch"}"#,
        br#""workspace_mismatch""# => r#"{"decision":"deny","reason":"workspace_mismatch"}"#,
        br#""native_tool_denied""# => r#"{"decision":"deny","reason":"native_tool_denied"}"#,
        br#""unknown_server""# => r#"{"decision":"deny","reason":"unknown_server"}"#,
        br#""invalid_args""# => r#"{"decision":"deny","reason":"invalid_args"}"#,
        br#""tool_not_granted""# => r#"{"decision":"deny","reason":"tool_not_granted"}"#,
        _ => DENY,
    })
}

fn main() {
    println!("{}", decision().unwrap_or(DENY));
}
