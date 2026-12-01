"""Start the Prometheus case scoping and troubleshooting guide: python app.py [--port 8765] [--sync-wiki]"""
from __future__ import annotations

import argparse
import webbrowser

from escalation import server, wiki


def main() -> None:
    parser = argparse.ArgumentParser(description="Case scoping and troubleshooting guide for missing Prometheus metrics (AKS and Arc-enabled Kubernetes)")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--sync-wiki", action="store_true", help="refresh the local cache of the internal wiki before starting (needs az login)")
    parser.add_argument("--no-browser", action="store_true")
    args = parser.parse_args()
    if args.sync_wiki:
        print("Syncing the internal wiki with your Azure CLI identity (read-only)...")
        print(wiki.sync())
    status = wiki.cache_status()
    if not status["pages"]:
        print("Note: the internal wiki cache is empty. Run with --sync-wiki (az login required) to include wiki excerpts and known issues.")
    httpd = server.serve(port=args.port)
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
