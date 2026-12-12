#!/usr/bin/env python3
"""Fake SSH server for integration tests (plan §8.7).

Reads commands from stdin, prints configurable banners/prompts,
echoes input, honors --exit-after, supports --password-prompt.
"""

from __future__ import annotations

import argparse
import sys
import time


def main() -> int:
    parser = argparse.ArgumentParser(description="Fake SSH server for testing")
    parser.add_argument("--banner", default="Welcome to fake SSH\n")
    parser.add_argument("--prompt", default="login: ")
    parser.add_argument("--password-prompt", default="Password: ")
    parser.add_argument("--exit-after", type=int, default=0, help="Exit after N commands")
    parser.add_argument("--delay", type=float, default=0.0, help="Delay before responses")
    args = parser.parse_args()

    # Print banner
    sys.stdout.write(args.banner)
    sys.stdout.flush()

    # Print initial prompt
    sys.stdout.write(args.prompt)
    sys.stdout.flush()

    command_count = 0

    try:
        while True:
            line = sys.stdin.readline()
            if not line:
                # EOF
                break

            line = line.rstrip("\n\r")

            if args.delay > 0:
                time.sleep(args.delay)

            if line.lower() == "exit":
                sys.stdout.write("logout\n")
                sys.stdout.flush()
                break

            # Echo the command
            sys.stdout.write(f"{line}\n")
            sys.stdout.flush()

            command_count += 1
            if args.exit_after > 0 and command_count >= args.exit_after:
                sys.stdout.write("Connection closed by foreign host\n")
                sys.stdout.flush()
                break

            # Print next prompt (alternate between login and password for testing)
            if command_count % 2 == 1:
                sys.stdout.write(args.password_prompt)
            else:
                sys.stdout.write(args.prompt)
            sys.stdout.flush()

    except KeyboardInterrupt:
        pass
    except BrokenPipeError:
        pass

    return 0


if __name__ == "__main__":
    sys.exit(main())
