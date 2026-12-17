"""Optional, read-only deployment check. A local diagnostic can disqualify
a host. It cannot establish trust on behalf of the protected service.
"""
import os
import re
import subprocess
import sys


def local_obstacle():
    """Report only positive evidence. Never run a command as another user,
    ask for a password, or accept a negative sudo listing as proof of isolation.
    """
    if sys.platform not in ("linux", "darwin"):
        return "This platform has no verified local isolation check."
    if os.geteuid() == 0:
        return "This process already has administrator rights."
    try:
        result = subprocess.run(
            ["/usr/bin/sudo", "-n", "-l"], stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=3,
            env={"LC_ALL": "C", "PATH": "/usr/bin:/bin"})
    except (OSError, subprocess.TimeoutExpired):
        return "Could not check this account’s administrator permissions."
    if result.returncode:
        return "Administrator permissions could not be checked without interaction."
    # Only diagnose an explicit broad grant. Parsing arbitrary sudoers policy
    # (including exceptions or other privileged paths) cannot prove safety.
    if re.search(rb"(?m)^[ \t]*\((?:ALL|root)(?:[ \t]*:[ \t]*ALL)?\)[ \t]+NOPASSWD:[ \t]*ALL[ \t]*$",
                 result.stdout):
        return ("This account has a rule allowing administrator commands without a password. "
                "A separate account here cannot protect sign-ins from agents running with that authority.")
    return "This check cannot establish that agents lack administrator access."


def report():
    return ("Hosted sign-ins are off. " + local_obstacle() + "\n"
            "Use a service outside agent control with independent project identity and approval. "
            "This release supports setup checks only. Existing connections are unchanged.")
