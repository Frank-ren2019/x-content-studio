"""双栈启动入口：同时监听 IPv4 和 IPv6，让 localhost 和 127.0.0.1 都能访问。

用法（在项目根目录）：
    ./app/.venv/bin/python -m app.serve
"""
import socket

import uvicorn
from uvicorn.config import LOGGING_CONFIG

PORT = 8010


def _dual_stack_socket(port: int) -> socket.socket:
    """创建一个 IPv6 双栈 socket，V6ONLY=0 时同时接受 IPv4 映射连接。"""
    sock = socket.socket(socket.AF_INET6, socket.SOCK_STREAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    try:
        sock.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 0)
    except OSError:
        # 某些系统不支持关闭 V6ONLY，退回纯 IPv4 监听
        sock.close()
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        sock.bind(("0.0.0.0", port))
    else:
        sock.bind(("::", port))
    sock.listen(2048)
    return sock


def main() -> None:
    sock = _dual_stack_socket(PORT)
    config = uvicorn.Config(
        "app.main:app",
        log_level="info",
        access_log=False,
        log_config=LOGGING_CONFIG,
    )
    server = uvicorn.Server(config)
    print(f"X Content Studio 启动：http://localhost:{PORT}/admin/")
    server.run(sockets=[sock])


if __name__ == "__main__":
    main()
