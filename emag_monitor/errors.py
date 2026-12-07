class AccessFailure(ValueError):
    """An unusable response; explicit blocks require operator intervention."""

    def __init__(self, message, *, retryable=False, kind='access'):
        super().__init__(message)
        self.retryable = retryable
        self.kind = kind


class PageCoverageFailure(ValueError):
    """A successful, unchallenged page has no supported purchasable-offer markup."""
