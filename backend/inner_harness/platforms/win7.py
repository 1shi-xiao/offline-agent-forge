from .windows import WindowsPlatform


class Win7Platform(WindowsPlatform):
    name = "win7"

    def identity(self):
        result = super().identity()
        result["qualification"] = "requires-exact-Win7-target-test"
        result["constraints"] = ["No ConPTY", "Nested Windows Jobs are unavailable; failed assignment refuses code execution"]
        return result
