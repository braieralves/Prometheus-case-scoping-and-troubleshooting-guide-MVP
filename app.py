"""Start the Prometheus case scoping and troubleshooting guide: python app.py [--port 8765] [--sync-wiki]"""
from __future__ import annotations

import argparse
import os
import webbrowser

from escalation import docs, server, wiki


def main() -> None:
    parser = argparse.ArgumentParser(description="Case scoping and troubleshooting guide for missing Prometheus metrics (AKS and Arc-enabled Kubernetes)")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--sync-wiki", action="store_true", help="refresh the local cache of the internal wiki before starting (needs az login)")
    parser.add_argument("--sync-docs", action="store_true", help="refresh the local cache of the public Azure Monitor documentation before starting")
    parser.add_argument("--no-browser", action="store_true")
    parser.add_argument("--no-ai", action="store_true", help="do not use Claude Sonnet 5.5 through the GitHub Copilot CLI; use the built-in rule-based conversation")
    args = parser.parse_args()
    if args.no_ai:
        os.environ["PROMETHEUS_GUIDE_AI"] = "off"
    if args.sync_wiki:
        print("Syncing the internal wiki with your Azure CLI identity (read-only)...")
        print(wiki.sync())
    if args.sync_docs:
        print("Syncing the public Azure Monitor documentation...")
        print(docs.sync())
    else:
        docs.ensure_async()  # first run or a cache older than two weeks: refreshed in the background
    status = wiki.cache_status()
    if not status["pages"]:
        print("Note: the internal wiki cache is empty. Run with --sync-wiki (az login required) to include wiki excerpts and known issues.")
    try:
        httpd = server.serve(port=args.port)
    except OSError:
        raise SystemExit(f"Port {args.port} is already in use, probably by another copy of this guide that is still running. "
                         f"Close it (or use --port with another number) and start again.")
    url = f"http://127.0.0.1:{args.port}/"
    print(f"Prometheus Case Scoping and Troubleshooting Guide running at {url}  (Ctrl+C to stop)")
    if not args.no_browser:
        webbrowser.open(url)
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        httpd.server_close()


if __name__ == "__main__":
    main()
