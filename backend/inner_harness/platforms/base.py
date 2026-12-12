"""Platform contract: own a launched process range before releasing its code."""
class ProcessScope:
    def attach(self, process):
        raise NotImplementedError

    def terminate(self):
        raise NotImplementedError

    def wait_empty(self, timeout):
        raise NotImplementedError

    def close(self):
        raise NotImplementedError


class Platform:
    name = "unsupported"
    start_new_session = False

    def create_scope(self):
        raise NotImplementedError

    def pid_running(self, pid):
        raise NotImplementedError

    def identity(self):
        return {"provider": self.name, "containment": "unspecified"}
