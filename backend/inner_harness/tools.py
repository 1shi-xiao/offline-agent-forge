class PythonTool:
    name = "execute_python"

    def __init__(self, executor, workspace, timeout=20, output_limit=32768):
        self.executor = executor
        self.workspace = workspace
        self.timeout = timeout
        self.output_limit = output_limit

    def schema(self):
        return {"type": "function", "function": {"name": self.name,
                "description": "Execute Python code using the installed environment. Do not install packages. Follow the execution policy in the system message; the tool result reports the actual restrictions and cleanup status. For long office documents, inspect headings/table counts first, then read relevant paragraph/table ranges in small chunks. Do not print whole documents or image/base64 data. Save lengthy extracted text to workspace files and return paths, counts and relevant excerpts. Large completed outputs may be shortened in model context; reread specific source sections rather than repeating edits or other side effects.",
                "parameters": {"type": "object", "properties": {"code": {"type": "string"}}, "required": ["code"], "additionalProperties": False}}}

    def execute(self, arguments, cancel):
        if set(arguments) != {"code"} or not isinstance(arguments["code"], str):
            return {"error": {"kind": "invalid_arguments", "message": "Expected only a string code parameter"}}
        return self.executor.execute(arguments["code"], self.workspace, cancel, self.timeout, self.output_limit)
