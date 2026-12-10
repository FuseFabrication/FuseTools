#!/usr/bin/env python3
"""Bus Bar Nester - drop part DXFs, enter quantities, get common-line nested
DXFs on fixed-length stock (2, 3, 4, 5 inch widths sorted automatically).
Runs a small local page; everything is done in the browser, nothing is sent anywhere.
"""
import os

TITLE = "Bus Bar Nester"
HERE = os.path.dirname(os.path.abspath(__file__))
PAGE_FILE = os.path.join(HERE, "bus_bar_nester.html")


def main():
    import threading
    import webbrowser
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_GET(self):
            if self.path.split("?")[0] in ("/", "/index.html"):
                try:
                    with open(PAGE_FILE, "rb") as f:
                        body = f.read()
                except OSError:
                    body = b"bus_bar_nester.html is missing from the tool folder."
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
            else:
                self.send_response(404)
                self.end_headers()

    srv = None
    for port in range(8780, 8880):
        try:
            srv = ThreadingHTTPServer(("127.0.0.1", port), Handler)
            break
        except OSError:
            continue
    if srv is None:
        raise RuntimeError("No free port found")
    url = "http://127.0.0.1:%d/" % port
    print(TITLE + " running at " + url, flush=True)
    threading.Timer(0.5, lambda: webbrowser.open(url)).start()
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
