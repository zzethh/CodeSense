from __future__ import annotations


class RepositoryError(Exception):

    http_status = 400


class InvalidRepositoryInput(RepositoryError):

    http_status = 422


class ArchiveError(RepositoryError):
    pass


class UnsafeArchive(ArchiveError):
    pass


class LimitExceeded(RepositoryError):

    http_status = 413


class RepositoryNotFound(RepositoryError):

    http_status = 404


class UnsupportedSource(RepositoryError):
    pass


class FetchError(RepositoryError):

    http_status = 502
