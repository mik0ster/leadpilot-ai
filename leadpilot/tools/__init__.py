"""Application-level tools."""


class ToolError(Exception):
    """Only fixed error codes may cross the dispatch boundary."""
