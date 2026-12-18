"""Compatibility entry point. Installed clients can use 'kb find' and 'kb get'."""

from kb.client.fetch_original import Failure, client, find, get, main, metadata

__all__ = ["Failure", "client", "find", "get", "main", "metadata"]

if __name__ == "__main__":
    raise SystemExit(main())
