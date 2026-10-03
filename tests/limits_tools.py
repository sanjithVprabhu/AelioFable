"""Module-level tools for process-isolation tests (must be picklable)."""
import os
import time


def hang(world, args):
    with open(args["pidfile"], "w") as f:
        f.write(str(os.getpid()))
    time.sleep(120)
    return {"late": True}


def quick(world, args):
    return {"pid": os.getpid()}
