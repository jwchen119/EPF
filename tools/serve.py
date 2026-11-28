#!/usr/bin/env python3
"""Stand in for the server, to try pictures on the real frame.

Speaks the frame's two requests (/download and /sleep) and hands out the given
pictures in turn, one per /download, so each button press on a frame running
the xiao_esp32c6_test firmware shows the next one.

    python tools/serve.py photo.jpg poster.png --method poster
    python tools/serve.py bars.npy          # .npy = ready-made palette indices, 480 x 800

Then flash the frame to point here (from Arduino/):
    EPF_TEST_SERVER=http://<this-computer's-ip>:8092 pio run -e xiao_esp32c6_test -t upload
"""
import argparse
import json
from http.server import BaseHTTPRequestHandler, HTTPServer

import numpy as np
from PIL import Image

from preview import add_picture_options, dither, imaging, render


def main():
    p = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    p.add_argument("images", nargs="+")
    p.add_argument("--port", type=int, default=8092)
    add_picture_options(p)
    a = p.parse_args()
    served = [0]

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            if self.path == "/download":
                path = a.images[served[0] % len(a.images)]
                served[0] += 1
                indices = np.load(path) if path.endswith(".npy") else render(path, a)[1]
                # Packed by the server's own code, so the frame gets what it would in use
                pure = Image.fromarray(dither.PURE8[indices], "RGB")
                body, ctype = imaging.convert_to_c_code_in_memory(pure).getvalue(), "text/plain"
                print(f"sending {path}")
            elif self.path == "/sleep":
                body, ctype = json.dumps({"sleep_duration": 3600000}).encode(), "application/json"
            else:
                self.send_error(404)
                return
            self.send_response(200)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    print(f"serving {len(a.images)} picture(s) on port {a.port}")
    HTTPServer(("0.0.0.0", a.port), Handler).serve_forever()


if __name__ == "__main__":
    main()
