"""Drop repeated "Inherited overloads" helpers from shiboken's generated wrapper headers.

shiboken 6.11/6.12 re-emits a class's non-virtual overloads of a name after each virtual overload
it overrides; with two virtual overloads (Image::setImage) the helper appears twice and the header
does not compile ("class member cannot be redeclared"). Only lines of such a helper block (from the
comment to the next blank line) that repeat one already emitted in the same header are removed.

The typesystem cannot avoid it: remove="all" on the non-virtual overload still emits the helper
twice, and rename="setImageData" drops the helper, so the generated call of the renamed overload
through the wrapper class no longer finds the hidden base member.

    python dedupe_inherited_overloads.py <generated module dir>
"""

import pathlib
import sys

MARKER = "// Inherited overloads, because the using keyword"

for header in sorted(pathlib.Path(sys.argv[1]).glob("*_wrapper.h")):
    lines = header.read_text().splitlines(keepends=True)
    out, seen, in_block = [], set(), False
    for line in lines:
        if in_block:
            if not line.strip():  # a blank line ends the helper block
                in_block = False
            elif line in seen:
                continue
            else:
                seen.add(line)
        if MARKER in line:
            in_block = True
        out.append(line)
    if len(out) != len(lines):
        header.write_text("".join(out))
        print(f"dedupe_inherited_overloads: {header.name}: {len(lines) - len(out)} line(s)")
