"""Run the same MOSS merge worker used by managed Linux deployments."""
from pathlib import Path
import runpy


if __name__ == '__main__':
    worker = Path(__file__).resolve().parents[1] / 'packages/core/src/opendirector/infrastructure/merge_moss_cuda.py'
    runpy.run_path(str(worker), run_name='__main__')
