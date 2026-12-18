"""Compatibility entry point. Installed clients can use 'kb query'."""

from kb.client.query import main

if __name__ == "__main__":
    raise SystemExit(main())
