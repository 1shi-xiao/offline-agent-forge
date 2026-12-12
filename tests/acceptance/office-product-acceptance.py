"""Check the shipped runtime/office files through the product's active executor.

Only caller-selected disposable output is written. No external model or key is used.
Also runs under pythonw, writing every result to --report.
"""
import argparse
import importlib.util
import json
import platform
from pathlib import Path
import sys
import threading


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--package', type=Path, required=True)
    parser.add_argument('--out', type=Path, required=True)
    parser.add_argument('--report', type=Path, required=True)
    args = parser.parse_args()
    package = args.package.resolve()
    output = args.out.resolve()
    output.mkdir(parents=True, exist_ok=True)
    # This controller is trusted test code; it loads only the candidate package.
    sys.path.insert(0, str(package / 'backend'))
    spec = importlib.util.spec_from_file_location('product_acceptance_app', package / 'app/app.py')
    app = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(app)
    catalog = app.office_capabilities()
    runner = package / ('app/native/bwrap' if sys.platform.startswith('linux') else 'app/native/inner-harness-sandbox.exe')
    from inner_harness.executor import PythonExecutor
    from inner_harness.platforms import select_platform
    executor = PythonExecutor(app.default_runtime(package) if hasattr(app,'default_runtime') else package/'runtime-python/python.exe', select_platform(),
                              sandbox_mode='workspace-write', sandbox_runner=runner)
    acceptance = package / 'packs/office-common/acceptance.py'
    # The standard office suite itself runs under the restricted child. Its
    # generated files and report stay in the selected disposable workspace.
    code = ('import runpy,sys\n'
            'sys.argv=[%r,"--out",%r,"--report",%r]\n'
            'runpy.run_path(%r,run_name="__main__")\n') % (
                str(acceptance), str(output / 'files'), str(output / 'office.json'), str(acceptance))
    result = executor.execute(code, output, threading.Event(), timeout=120, output_limit=65536)
    report = {'host': platform.platform(), 'python': sys.version,
              'package': str(package), 'catalog': catalog, 'execution': result,
              'model': 'none; offline file operations only'}
    try:
        report['office'] = json.loads((output / 'office.json').read_text(encoding='utf-8'))
    except (OSError, ValueError):
        report['office'] = None
    report['passed'] = bool(result['errorKind'] is None and result['exitCode'] == 0
                            and result['cleanupVerified'] and result['sandbox']['enforced']
                            and report['office'] and report['office']['successful']
                            and all(not row.get('missing') for row in report['office']['modules']))
    args.report.parent.mkdir(parents=True, exist_ok=True)
    args.report.write_text(json.dumps(report, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    if sys.stdout is not None:
        print(json.dumps({'passed': report['passed'], 'report': str(args.report)}, ensure_ascii=False))
    return 0 if report['passed'] else 1


if __name__ == '__main__':
    sys.exit(main())
