import asyncio

from mcp.server.fastmcp import FastMCP


probe = FastMCP("AI-Spider stdio probe")


@probe.tool()
async def probe_wait(seconds: int = 5) -> dict:
    """等待指定秒数并回报，探测客户端时限，无业务写入。"""
    seconds = min(90, max(1, seconds))
    await asyncio.sleep(seconds)
    return {"completed": True, "waited_seconds": seconds}


if __name__ == "__main__":
    probe.run(transport="stdio")
