"""Compare retained output bytes and Python polling allocations; not Windows RSS."""
import json
import sys
import tempfile
import tracemalloc
from pathlib import Path
from kiro_byo.process_manager import ByteRingBuffer, ProcessManager

buf = ByteRingBuffer(1024 * 1024)
buf.append(b'x' * (1024 * 1024))
tracemalloc.start()
text = buf.tail_text(256)
_, poll_peak = tracemalloc.get_traced_memory()
tracemalloc.stop()
with tempfile.TemporaryDirectory() as tmp:
    manager = ProcessManager()
    try:
        handles = []
        for _ in range(8):
            h = manager.start([sys.executable, '-c', "import sys; sys.stdout.write('x'*1048576); sys.stderr.write('y'*1048576)"], command='benchmark', cwd=Path(tmp), initial_wait_ms=0)
            h.proc.wait(timeout=10)
            for reader in h._readers:
                reader.join(timeout=10)
            manager.snapshot(h.process_id)
            handles.append(h)
        retained = sum(len(buf.snapshot_bytes()[0]) for h in handles for buf in (h.stdout, h.stderr))
    finally:
        manager.close()
print(json.dumps({'retained_output_bytes_8_completed_processes': retained, 'poll_peak_python_bytes_1MiB_buffer_256_chars': poll_peak, 'platform': sys.platform}, indent=2))
