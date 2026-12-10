"""CadQuery self-test used by build_mac.py (and runnable by hand).

Makes a 10 x 10 x 10 box, writes it to a STEP file, reads it back and meshes it with the
same CadQuery calls the STEP Viewer uses. Prints "CADQUERY OK ..." and returns 0 if all of
that works, otherwise prints the real error and returns 1.

    python cq_selftest.py [path-to-write-the-test-STEP-file]

build_mac.py runs it twice: once in the build environment (is cadquery installed and
working?) and once INSIDE the built program (did PyInstaller pack OpenCascade's libraries?).
The second one is the check that matters for the app.
"""
import os
import sys
import tempfile
import traceback


def main():
    try:
        import cadquery as cq
        box = cq.Workplane("XY").box(10, 10, 10)
        out = sys.argv[1] if len(sys.argv) > 1 else os.path.join(tempfile.mkdtemp(), "box.step")
        cq.exporters.export(box, out)
        shape = cq.importers.importStep(out).vals()[0]
        bb = shape.BoundingBox()
        faces = shape.Faces()
        tris = 0
        for f in faces:
            verts, t = f.tessellate(max(bb.DiagonalLength, 1e-9) * 0.0004, 0.15)
            tris += len(t)
        vol = shape.Volume()
        if abs(vol - 1000.0) > 1e-3 or len(faces) != 6 or tris < 12:
            print("CADQUERY WRONG RESULT: volume %s, faces %d, triangles %d" % (vol, len(faces), tris))
            return 1
        print("CADQUERY OK: volume %.1f mm3, %d faces, %d triangles" % (vol, len(faces), tris))
        return 0
    except Exception:  # noqa: BLE001
        traceback.print_exc()
        print("CADQUERY FAILED")
        return 1


if __name__ == "__main__":
    sys.exit(main())
