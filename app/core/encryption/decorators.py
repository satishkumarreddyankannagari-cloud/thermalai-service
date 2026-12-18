def encrypted(func):
    """
    Mark an API endpoint as requiring
    application-level request/response encryption.
    """
    func.requires_encryption = True
    return func


def unencrypted(func):
    """
    Explicitly mark an API endpoint as not requiring
    application-level request/response encryption.
    """
    func.requires_encryption = False
    return func