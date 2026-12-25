class LibraryError(Exception):
    """An actionable error safe to show in the CLI and the local workbench."""


class ValidationError(LibraryError):
    """Invalid input, as opposed to a storage, database or provider failure."""
