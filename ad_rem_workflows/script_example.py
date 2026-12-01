"""Example entry point for a trusted JSON stdio module."""
import json
import sys


def main():
    job = json.load(sys.stdin)
    json.dump({"front": " ".join(job["inputs"]["front"].split())}, sys.stdout)


if __name__ == "__main__":
    main()
