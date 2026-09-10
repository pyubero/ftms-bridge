"""FTMS bridge entry point (Phase 0).

M0.1 scaffolding: a runnable no-op that starts and exits cleanly. Later
milestones (M0.2+) fill main() with BLE scan/connect, telemetry parsing, the
FTMS control point, reconnection, and the WebSocket server.
"""
import asyncio


async def main() -> None:
    print("ftms-bridge: started (no-op scaffold), exiting cleanly.")


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        pass
