class FacebookGqlScraperException(Exception):
    """Base for all errors raised by this library."""


# Session / auth 
class SessionExpiredError(FacebookGqlScraperException):
    """Facebook invalidated the session (cookie expired or was revoked)."""


# Access 
class FacebookAccessException(FacebookGqlScraperException):
    """Facebook refused access to the requested resource."""


# Not found 
class FacebookNotFoundError(FacebookGqlScraperException):
    """The requested resource does not exist on Facebook."""


class ProfileNotFoundError(FacebookNotFoundError):
    """The profile was not found on Facebook."""


class PostNotFoundError(FacebookNotFoundError):
    """The post was not found on Facebook."""

class MediaPostNotFoundError(FacebookNotFoundError):
    """The media post was not found on Facebook."""
    
class GroupNotFoundError(FacebookNotFoundError):
    """The group was not found on Facebook."""

class MarketplaceListingNotFoundError(FacebookNotFoundError):
    """The Marketplace listing was not found on Facebook."""

class AdvertisementNotFoundError(FacebookNotFoundError):
    """The Advertisement was not found on Facebook."""

# Resource not exposed 
class ResourceNotAvailableException(FacebookAccessException):
    """The resource exists but is not exposed by this profile/group."""

class LoginRequiredError(FacebookAccessException):
    """The requested resource or data is only available to logged-in Facebook users."""

class FollowersNotAvailableException(ResourceNotAvailableException):
    """The profile does not expose its followers list."""


class FolloweesNotAvailableException(ResourceNotAvailableException):
    """The profile does not expose its following list."""


class FriendFollowersNotAvailableException(ResourceNotAvailableException):
    """The profile does not expose friends with follower relationships."""


class FriendFolloweesNotAvailableException(ResourceNotAvailableException):
    """The profile does not expose friends with following relationships."""


class PhotoNotAvailableException(ResourceNotAvailableException):
    """The profile does not expose its photos."""


class ReelsNotAvailableException(ResourceNotAvailableException):
    """The profile does not expose its reels."""

class NotFacebookProfileException(FacebookGqlScraperException):
    """The Profile belongs to another platform (e.g. Instagram), not a Facebook profile."""

class DocIdStillInvalidError(FacebookGqlScraperException):
    """Facebook rejected the doc_id even after re-capturing."""


class DtsgTokenStillInvalidError(FacebookGqlScraperException):
    """Facebook rejected the fb_dtsg token even after re-capturing."""

class DtsgTokenFetchError(FacebookGqlScraperException):
    """Failed to obtain the fb_dtsg token from Facebook."""

class LsdTokenFetchError(FacebookGqlScraperException):
    """Failed to obtain the lsd token from Facebook."""

class SchemaChangedError(FacebookGqlScraperException):
    """Facebook's GraphQL schema for an operation changed — variables no longer match."""

class EmptyNodeError(FacebookGqlScraperException):
    """Facebook return empty node response."""

class RateLimitExceededError(FacebookGqlScraperException):
    """Facebook rate limit was exceeded. Requests are temporarily restricted."""

# Auth
class InvalidCredentialsError(FacebookGqlScraperException):
    """The provided identifier/password combination was rejected by Facebook."""

class UnsupportedChallengeError(FacebookGqlScraperException):
    """Facebook presented challenge type the SDK does not support."""

# Captcha
class CaptchaRequiredError(FacebookGqlScraperException):
    """Facebook requires a captcha but no ``on_captcha`` handler was provided."""

class CaptchaFailedToSolveError(FacebookGqlScraperException):
    """The ``on_captcha`` handler returned no token or the solver failed."""

class CaptchaRejectedError(FacebookGqlScraperException):
    """Facebook rejected the captcha token returned by ``on_captcha``."""

# Two-factor 
class TwoFactorAuthenticationFailedError(FacebookGqlScraperException):
    """Facebook two-factor authentication still incorrect after the maximum number of attempts."""

# ---------- invalid usage ----------

class InvalidUsageError(FacebookGqlScraperException, ValueError):
    """The SDK was called incorrectly (bad value, missing required parent, …)."""


class InvalidIdTypeError(InvalidUsageError):
    """The provided id belongs to a different entity type than the one requested."""