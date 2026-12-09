"""Lab run: the real worker loop, runner and container launcher, one task at a time.

Only the two host checks a throwaway machine cannot provide are stubbed (the
XFS project-quota helper and the nftables boundary helper), and the output
names them. Everything else is the code a production controller runs.
"""
import asyncio
import json
import os
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

import httpx  # noqa: E402

from roo.proactive.client import BackendClient  # noqa: E402
from roo.proactive.config import WorkerConfig  # noqa: E402
from roo.proactive.docker import SANDBOX_BRIDGES, DockerTaskLauncher  # noqa: E402
from roo.proactive.worker import Worker  # noqa: E402

STUBBED = set()


class LabLauncher(DockerTaskLauncher):
    async def _privileged_check(self, executable, *args):
        STUBBED.add(" ".join((os.path.basename(executable), *args[:1])))
        if executable.endswith("roo-hermes-network"):
            return {"ok": True, "networks": SANDBOX_BRIDGES, "host_input_drop": True}
        result = {"ok": True, "task_root": str(self.config.state_root)}
        if args[0] == "prepare":
            result["attempt"] = args[1]
        return result


async def main():
    config = WorkerConfig.from_env(os.environ)
    launcher = LabLauncher(config)
    await launcher.preflight()
    await launcher.recover()
    async with httpx.AsyncClient(trust_env=False, verify=os.environ["LAB_CA"]) as transport:
        worker = Worker(config, BackendClient(config, transport), launcher)
        # One claim per queued task, then one more that must find nothing.
        runs = [await worker.run_once() for _ in range(int(os.environ.get("LAB_RUNS", "2")))]
    left = sorted(path.name for path in config.state_root.iterdir() if path.name != ".controller.lock")
    print(json.dumps({"runs": runs, "stubbed_host_checks": sorted(STUBBED), "task_dirs_left": left}))


asyncio.run(main())
