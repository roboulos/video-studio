"""Start a job through the MCP client over stdio and wait for it: run_job.py <tool> <project_id>. Prints the final state."""
import asyncio, json, os, sys
from mcp.client.client import Client
from mcp.client.stdio import StdioServerParameters
HERE = os.path.dirname(os.path.abspath(__file__))


async def main(tool, pid):
    params = StdioServerParameters(command=sys.executable, args=[os.path.join(HERE, "studio_mcp.py")], env=dict(os.environ))
    async with Client(params) as c:
        job = (await c.call_tool(tool, {"project_id": pid})).structured_content
        while True:
            await asyncio.sleep(3)
            st = (await c.call_tool("get_job", {"project_id": pid, "job_id": job["job_id"]})).structured_content
            print(f"{st['progress']:.0%} {st['phase']}", file=sys.stderr)
            if st["status"] != "working":
                print(json.dumps(st, indent=1))
                return

asyncio.run(main(sys.argv[1], sys.argv[2]))
