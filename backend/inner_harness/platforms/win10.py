from .windows import WindowsPlatform


class Win10Platform(WindowsPlatform):
    name = "windows-modern"

    def identity(self):
        result = super().identity()
        result["qualification"] = "per-version-target-test-required"
        return result
