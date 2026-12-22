"""PC 端 HTTP + WebSocket 零损耗 TCP 双工桥接服务.

用途:
  当香橙派通过网线直连电脑 (192.168.10.50:8000)，而安卓手机连在局域网 Wi-Fi 或 USB ADB 时，
  在电脑上运行本脚本即可把电脑的 0.0.0.0:8000 实时透传至 192.168.10.50:8000（同时支持 REST 与 WebSocket）。
"""

from __future__ import annotations

import argparse
import asyncio
import logging


async def _pipe(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
    try:
        while True:
            chunk = await reader.read(16384)
            if not chunk:
                break
            writer.write(chunk)
            await writer.drain()
    except Exception:
        pass
    finally:
        try:
            writer.close()
        except Exception:
            pass


async def handle_client(
    client_reader: asyncio.StreamReader,
    client_writer: asyncio.StreamWriter,
    target_host: str,
    target_port: int,
) -> None:
    try:
        remote_reader, remote_writer = await asyncio.wait_for(
            asyncio.open_connection(target_host, target_port), timeout=4.0
        )
    except Exception:
        client_writer.close()
        return

    await asyncio.gather(
        _pipe(client_reader, remote_writer),
        _pipe(remote_reader, client_writer),
    )


async def run_bridge(listen_host: str, listen_port: int, target_host: str, target_port: int) -> None:
    server = await asyncio.start_server(
        lambda r, w: handle_client(r, w, target_host, target_port),
        host=listen_host,
        port=listen_port,
    )
    logging.info("TEC-11 Bridge listening on %s:%d -> %s:%d", listen_host, listen_port, target_host, target_port)
    async with server:
        await server.serve_forever()


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s")
    parser = argparse.ArgumentParser()
    parser.add_argument("--listen-host", default="0.0.0.0")
    parser.add_argument("--listen-port", type=int, default=8000)
    parser.add_argument("--target-host", default="192.168.10.50")
    parser.add_argument("--target-port", type=int, default=8000)
    args = parser.parse_args()
    asyncio.run(run_bridge(args.listen_host, args.listen_port, args.target_host, args.target_port))


if __name__ == "__main__":
    main()
