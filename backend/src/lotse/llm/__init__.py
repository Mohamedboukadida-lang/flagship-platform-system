"""The only package that talks to models.

onnxruntime (1.32 on Linux) sends usage telemetry to Microsoft unless ORT_DISABLE_TELEMETRY is
set when the library loads; its `disable_telemetry_events()` does not stop it (checked with
strace, docs/what-broke.md). Only llm.rerank imports onnxruntime, and this package runs first,
so setting the variable here covers the API, the worker, scripts and tests. The image sets it
too.
"""

import os

os.environ["ORT_DISABLE_TELEMETRY"] = "1"
