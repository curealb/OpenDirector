"""One distribution, retaining the core/API source boundaries."""
import os
from pathlib import Path
import shutil

from setuptools import Distribution, find_packages, setup
from setuptools.command.bdist_wheel import bdist_wheel
from setuptools.command.build_py import build_py


class DesktopBuild(build_py):
    def run(self):
        super().run()
        desktop = Path('apps/desktop')
        modules = desktop / 'node_modules'
        pi = modules / '@earendil-works/pi-coding-agent'
        target = Path(self.build_lib) / 'opendirector/_bundled/pi'
        shutil.copytree(pi / 'dist/bundle', target / 'dist/bundle')
        shutil.copy2(pi / 'package.json', target)
        shutil.copy2(desktop / 'installer/LICENSE.pi', target)
        photon = '@silvia-odwyer/photon-node'
        shutil.copytree(modules / photon, target / 'node_modules' / photon)


class BundledDistribution(Distribution):
    def has_ext_modules(self):
        return True


class PlatformWheel(bdist_wheel):
    def get_tag(self):
        return 'py3', 'none', super().get_tag()[2]


desktop_wheel = os.environ.get('OPENDIRECTOR_DESKTOP_WHEEL') == '1'
setup(
    packages=find_packages('packages/core/src') + find_packages('apps/api/src'),
    package_dir={'opendirector': 'packages/core/src/opendirector',
                 'opendirector_api': 'apps/api/src/opendirector_api'},
    package_data={'opendirector': ['_bundled/**/*', 'application/motion/motion_runtime/*', 'domain/local-model-recipes.json', 'domain/download-sources.toml', 'domain/local-omni-runtime/*.toml', 'domain/local-omni-runtime/*.lock', 'domain/local-omni-runtime/*.yaml',
                                  'domain/local-cuda-runtime/pyproject.toml', 'domain/local-cuda-runtime/uv.lock',
                                  'domain/local-cuda-runtime/runtime.json'], 'opendirector_api': ['example-canvases.json']},
    include_package_data=True,
    distclass=BundledDistribution,
    cmdclass={'bdist_wheel': PlatformWheel, 'build_py': DesktopBuild if desktop_wheel else build_py},
    options={'build': {'build_base': 'build/desktop-wheel/staging'}} if desktop_wheel else {},
)
