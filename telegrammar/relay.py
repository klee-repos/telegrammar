"""Join the stdio of an MCP client to the tool socket of the chat process.

`claude` starts this file as its MCP server: `python relay.py SOCKET`. It copies each line from
stdin to the Unix socket and each line from the socket to stdout, and holds nothing else: no
setting, no key, no journal. Every tool runs inside the chat process (telegrammar/rpc.py).
It uses the standard library only and is run by its absolute path, so it needs no package path.
"""
import socket
import sys
import threading


def main(argv: list[str]) -> int:
    if len(argv) != 2:
        print("usage: relay.py SOCKET", file=sys.stderr)
        return 2
    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    try:
        s.connect(argv[1])
    except OSError as exc:
        print(f"relay: cannot reach the chat process: {exc}", file=sys.stderr)
        return 1

    def to_socket() -> None:
        try:
            for line in sys.stdin.buffer:
                s.sendall(line)
        except OSError:
            pass
        finally:
            try:
                s.shutdown(socket.SHUT_WR)
            except OSError:
                pass

    threading.Thread(target=to_socket, daemon=True).start()
    out = sys.stdout.buffer
    try:
        for line in s.makefile("rb"):
            out.write(line)
            out.flush()
    except OSError:
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
