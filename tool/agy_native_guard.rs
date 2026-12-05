//! Fixed Windows hook relay. Policy decisions belong to the app that admitted this process.
use std::env;
use std::io::{self, Read, Write};
use std::net::{Ipv4Addr, SocketAddr, TcpStream};
use std::time::Duration;

fn permitted() -> io::Result<bool> {
    let mut args = env::args_os().skip(1);
    let port = args.next().and_then(|p| p.to_str()?.parse::<u16>().ok());
    let Some(port) = port.filter(|p| *p != 0 && args.next().is_none()) else {
        return Ok(false);
    };
    let mut event = Vec::new();
    io::stdin().take(100_001).read_to_end(&mut event)?;
    if event.is_empty() || event.len() > 100_000 {
        return Ok(false);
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
    Ok(reply.len() <= 4096 && reply.starts_with(b"HTTP/1.0 200 OK\r\n") && body == Some(b"true"))
}

fn main() {
    let verdict = if permitted().unwrap_or(false) {
        "auto_approve"
    } else {
        "deny"
    };
    println!("{{\"decision\":\"{verdict}\"}}");
}
