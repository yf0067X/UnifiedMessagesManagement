"""让只监听 127.0.0.1 的服务，也能被 [::1] 连上。

为什么需要它：Node 17 以后 `dns.lookup("localhost")` 按系统返回顺序取第一条，
Windows 上通常是 ::1，而 wsgi 只绑了 IPv4，于是隧道客户端连 localhost 会直接
连不上——表现就是公网访问一直 503，而本机浏览器（走 127.0.0.1）一切正常。
这个中继在 [::1]:8000 上接住这些连接，原样转发到 127.0.0.1:8000。

用法：

    python scripts\\ipv6_relay.py            # 默认 8000
    python scripts\\ipv6_relay.py --port 8023
"""

import argparse
import asyncio


async def pipe(reader, writer):
    try:
        while True:
            chunk = await reader.read(65536)
            if not chunk:
                break
            writer.write(chunk)
            await writer.drain()
    except (ConnectionResetError, BrokenPipeError):
        pass
    finally:
        try:
            writer.close()
        except Exception:
            pass


async def handle(client_reader, client_writer, target_port):
    try:
        up_reader, up_writer = await asyncio.open_connection("127.0.0.1", target_port)
    except OSError:
        client_writer.close()
        return
    await asyncio.gather(
        pipe(client_reader, up_writer),
        pipe(up_reader, client_writer),
    )


async def main(port):
    server = await asyncio.start_server(
        lambda r, w: handle(r, w, port), host="::1", port=port
    )
    print(f"[::1]:{port} -> 127.0.0.1:{port} 中继已启动")
    async with server:
        await server.serve_forever()


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=8000)
    args = ap.parse_args()
    try:
        asyncio.run(main(args.port))
    except KeyboardInterrupt:
        pass