"""Only for the disposable Linux container job. No accounts, tasks or model calls."""
import asyncio
import json

from roo.proactive.config import WorkerConfig
from roo.proactive.docker import DockerTaskLauncher


async def main():
    launcher = DockerTaskLauncher(WorkerConfig(backend_origin="https://backend.invalid"))
    await launcher.verify_broker()
    print("Verified broker network and health", flush=True)
    # No server requests or host mounts. The shim must pass its version and source
    # checks before it can advertise the HTTP MCP capability.
    process = await asyncio.create_subprocess_exec(
        "docker", "run", "--rm", "-i", "--init", "--network=none", "--read-only",
        "--cap-drop=ALL", "--security-opt=no-new-privileges:true", "--user=10000:10000",
        "--memory=2048m", "--memory-swap=2048m", "--cpus=2", "--pids-limit=256",
        "--tmpfs=/tmp:rw,nosuid,nodev,noexec,size=268435456,mode=1777",
        "--tmpfs=/workspace:rw,uid=10000,gid=10000,mode=0700",
        "--tmpfs=/state:rw,uid=10000,gid=10000,mode=0700",
        "roo-hermes:ci", stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
    )
    try:
        request = {"jsonrpc": "2.0", "id": 1, "method": "initialize",
                   "params": {"protocolVersion": 1, "clientInfo": {"name": "roo", "version": "1"},
                              "clientCapabilities": {}}}
        process.stdin.write(json.dumps(request).encode() + b"\n")
        await process.stdin.drain()
        line = await asyncio.wait_for(process.stdout.readline(), timeout=90)
        if not line:
            raise RuntimeError("Hermes exited before ACP initialization")
        response = json.loads(line)
        result = response["result"]
        if (response["id"] != 1 or result["protocolVersion"] != 1
                or result["agentCapabilities"]["mcpCapabilities"]["http"] is not True):
            raise RuntimeError("Incompatible ACP capabilities")
        print("Verified ACP initialization and HTTP MCP capability")
    finally:
        process.stdin.close()
        await asyncio.wait_for(process.wait(), timeout=30)


if __name__ == "__main__":
    asyncio.run(main())
