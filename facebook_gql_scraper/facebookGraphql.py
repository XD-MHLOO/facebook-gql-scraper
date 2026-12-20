import base64
import json
import logging
import os
import re
import secrets
import time
import uuid

from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from enum import Enum, auto
from typing import Callable, Literal, Optional
from urllib.parse import parse_qs, quote, unquote, urlparse

import requests
from bs4 import BeautifulSoup
from requests.cookies import create_cookie

from . import __version__
from .encrypt_password import encrypt_password
from .exceptions import (
    CaptchaFailedToSolveError,
    CaptchaRejectedError,
    CaptchaRequiredError,
    DocIdStillInvalidError,
    DtsgTokenFetchError,
    DtsgTokenStillInvalidError,
    EmptyNodeError,
    InvalidCredentialsError,
    LoginRequiredError,
    LsdTokenFetchError,
    RateLimitExceededError,
    SchemaChangedError,
    SessionExpiredError,
    TwoFactorAuthenticationError,
    UnsupportedChallengeError,
)
from .facebookConsolidater import consolidate_jsonl
from .facebookNoiseRemoval import remove_raw_facebook_json_noise
from .facebookOperationDiscovery import FacebookOperationDiscovery
from .spoof_signals import spoof_signals
from .unifiedFacebookParser import json_default, parse_facebook_payload
from facebook_gql_scraper.parserModels import *

logger = logging.getLogger(__name__)

@dataclass(frozen=True)
class CaptchaProps:
    """Captcha challenge details handed to ``on_captcha``.

    Fields:
        captcha_type: e.g. "ARKOSE_CAPTCHA", "GOOGLE_RECAPTCHA", "TEXT_CAPTCHA".
        consent_param: Facebook consent token for this challenge.
        iframe_url: URL of the ``fbsbx.com`` iframe that loads the CAPTCHA challenge.
        response: HTTP response containing the CAPTCHA challenge.
        user_agent: UA used for the iframe fetch.
        sitekey: reCAPTCHA site key (GOOGLE_RECAPTCHA only).
        action: reCAPTCHA action (GOOGLE_RECAPTCHA only).
        pk: Arkose public key (ARKOSE_CAPTCHA only).
        surl: Arkose surl host (ARKOSE_CAPTCHA only).
        image_bytes: CAPTCHA image (TEXT_CAPTCHA only).
        mp3_bytes: CAPTCHA audio (TEXT_CAPTCHA only).
    """
    captcha_type: Literal["ARKOSE_CAPTCHA", "GOOGLE_RECAPTCHA", "TEXT_CAPTCHA"]
    user_agent: str
    response: requests.Response
    consent_param: str | None = None
    iframe_url: str | None = None
    sitekey: str | None = None
    action: str | None = None
    pk: str | None = None
    surl: str | None = None
    image_bytes: str | None = None
    mp3_bytes: str | None = None

    
class LoginState(Enum):
    UNAUTHENTICATED = auto()
    TWO_FACTOR_AUTHENTICATING = auto()
    AUTHENTICATED = auto()
    
class FacebookContext:
    """
    Facebook request context.

    Manages the shared session, cookies, and GraphQL request state.

    :param login: Whether to enable login functionality. If ``True``, existing cookies are loaded (if provided) and credential login is attempted when the session is unauthenticated, provided ``credentials`` are supplied. If ``False``, cookies are not loaded and credential login is disabled.
    :param credentials: Tuple containing the Facebook email/phone/username and password, e.g. ``("user@example.com", "mypassword")``
    :param cookies_file: Path to the Facebook cookies JSON file.
    :param state_file: Path to the saved Facebook request state. (Saves Graphql doc ids and params for reusing)
    :param user_agent: User-Agent used for Facebook requests.
    :param on_captcha: Callback invoked when Facebook presents a CAPTCHA challenge.
        Receives a :class:`CaptchaProps` object and must return the solved CAPTCHA
        token as a string, or an empty string if solving fails.
        Example::

            def on_captcha(props: CaptchaProps) -> str:
                return solve_captcha(props)

    :param on_2fa: Callback invoked when Facebook requires two-factor authentication.
        Takes no arguments and must return a tuple containing the authentication
        method and code. The method must be ``"TOTP"`` or ``"BACKUP_CODES"``.
        Example::

            def on_2fa() -> tuple[str, str]:
                return "TOTP", generate_totp_code()
    :param max_captcha_attempts: Maximum number of CAPTCHA solving attempts.
    :param max_2fa_attempts: Maximum number of two-factor authentication solving attempts.
    :param proxy: Proxy URL used for Facebook HTTP/HTTPS requests.
    :param quiet: Whether to suppress progress messages.
    :param debug: Whether to save debug request/response data.
    :param debug_dir: Directory for debug files.
    """

    def __init__(
        self,
        login: bool = False,
        credentials: tuple[str, str] | None = None,
        cookies_file: Optional[str] = "facebook_cookies.json",
        state_file: str = "facebook_state.json",
        user_agent: Optional[str] = None,
        on_captcha: Callable[[CaptchaProps], str] | None = None,
        on_2fa: Callable[[], tuple[Literal["TOTP", "BACKUP_CODES"], str]] | None = None,
        max_captcha_attempts: int = 10,
        max_2fa_attempts: int = 10,
        proxy: Optional[str] = None,
        quiet: bool = False,
        debug: bool = False,
        debug_dir: str = "graphql_debug",
    ):
        self.login = login
        if credentials is not None:
            if not (isinstance(credentials, tuple) and len(credentials) == 2):
                raise ValueError("credentials must be (identifier, password)")
        self.credentials = credentials
        self.user_agent = user_agent if user_agent else (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
            "AppleWebKit/537.36 (KHTML, like Gecko) "
            "Chrome/151.0.0.0 Safari/537.36"
        )
        self._on_captcha = on_captcha
        if on_2fa:
            self._on_2fa = on_2fa
        self.max_captcha_attempts = max_captcha_attempts
        self.max_2fa_attempts = max_2fa_attempts
        self.quiet = quiet
        self.debug = debug
        self.debug_dir = debug_dir

        self._login_state = LoginState.UNAUTHENTICATED
        self._in_login_state = False

        self.session = requests.Session()
        self.session.headers.update(
            {
                "user-agent": self.user_agent,
                "accept": "*/*",
                "accept-language": "en-GB,en-US;q=0.9,en;q=0.8",
                "cache-control": "no-cache",
                "content-type": "application/x-www-form-urlencoded",
                "origin": "https://web.facebook.com",
                "pragma": "no-cache",
                "priority": "u=1, i",
                "sec-fetch-site": "same-origin",
                # Below are optional to have
                "referer": "https://web.facebook.com/",
                "sec-ch-ua": '"Chromium";v="152", "Not?A_Brand";v="24", "Google Chrome";v="152"',
                "sec-ch-ua-full-version-list": '"Chromium";v="152.0.7977.83", "Not?A_Brand";v="24.0.0.0", "Google Chrome";v="152.0.7977.83"',
                "sec-ch-ua-mobile": "?0",
                "sec-ch-ua-model": '""',
                "sec-ch-ua-platform": '"Windows"',
                "sec-ch-ua-platform-version": '"19.0.0"',
                "sec-fetch-dest": "empty",
                "sec-fetch-mode": "cors",
            }
        )

        if proxy:
            self.session.proxies.update(
                {
                    "http": proxy,
                    "https": proxy,
                }
            )
            self.session.verify = False

        self._cookies_file = cookies_file
        self._state_file = state_file

        # --- doc-id caches ---
        self.operations = {}  # { operation_name: {doctId, args}

        self.operation_discovery: FacebookOperationDiscovery= FacebookOperationDiscovery(self)


        # --- csrf token (lazy, refreshed on demand) ---
        self.csrf_token = None

        if self.login and self._cookies_file:
            self._ensure_cookies_file()
            self._load_cookies()
        self._load_state()

    def progress(self, message):
        """User-facing status. Visible by default. Silenced by quiet=True."""
        if not self.quiet:
            print(message, flush=True)

    # Cookie Handling
    def _ensure_cookies_file(self) -> None:
        if not self._cookies_file:
            return

        if not os.path.exists(self._cookies_file):
            os.makedirs(
                os.path.dirname(os.path.abspath(self._cookies_file)),
                exist_ok=True
            )

            with open(self._cookies_file, "w", encoding="utf-8") as f:
                json.dump([], f)

    def _load_cookies(self) -> None:
        """Load cookies from the cookies file into the session. No-op if file missing."""
        try:
            with open(self._cookies_file, "r", encoding="utf-8") as f:
                raw_cookies = json.load(f)
        except FileNotFoundError as e:
            return

        except json.JSONDecodeError as e:
            raise ValueError(
                f"Invalid JSON in cookies file: {self._cookies_file}"
            ) from e

        for c in raw_cookies:
            cookie = create_cookie(
                name=c["name"],
                value=c["value"],
                domain=c.get("domain", ""),
                path=c.get("path", "/"),
                secure=c.get("secure", False),
                expires=c.get("expires"),
                rest=c.get("rest", {}),
            )

            self.session.cookies.set_cookie(cookie)

    def _save_cookies(self):
        cookies = [
            {
                "name": c.name,
                "value": c.value,
                "domain": c.domain,
                "path": c.path,
                "secure": c.secure,
                "expires": c.expires,
                "rest": c._rest,
            }
            for c in self.session.cookies
        ]
        with open(self._cookies_file, "w") as f:
            json.dump(cookies, f, indent=2)

    # State Handling
    def _load_state(self):
        """Attempt to load previously-saved state (operations)."""
        try:
            with open(self._state_file, "r", encoding="utf-8") as f:
                state = json.load(f)
        except FileNotFoundError:
            return
        except (json.JSONDecodeError, OSError):
            return

        if state.get("version") != __version__:
            logger.info(
                "Discarding cached state: saved with version %r, current is %r",
                state.get("version"),
                __version__,
            )
            return

        self.operations = state.get("operations") or {}

    def _save_state(self):
        """Persist operation doc-ids and the dtsg token to disk."""

        with open(self._state_file, "w", encoding="utf-8") as f:
            state = {
                "version": __version__,
                "operations": self.operations,
            }

            json.dump(
                state,
                f, indent=2, ensure_ascii=False,
            )

    # Response Error Handling
    def _classify_error(self, response) -> Optional[str]:
        """Return 'schema', 'doc_id', or None from a GraphQL error response."""
        try:
            data = json.loads(response.text)
        except json.JSONDecodeError:
            return None
        if not isinstance(data, dict):
            return None

        messages = [
            (err or {}).get("message", "") for err in (data.get("errors") or [])
        ]

        for msg in messages:
            if "missing_required_variable_value" in msg:
                return "schema"
        for msg in messages:
            if "GraphQL document with ID" in msg and "was not found" in msg:
                return "doc_id"
        for msg in messages:
            if "Rate limit exceeded" in msg:
                return "rate_limit"
        for msg in messages:
            if "Unauthorized logged out query" in msg:
                return "login_required"
        # soft failure: HTTP 200, no errors, but the node is null
        if not messages:
            if (
                set(data.keys()) == {"data", "extensions"}
                and data["data"] == {"node": None}
                and data["extensions"].get("is_final") is True
            ):
                return "empty_node"
                
        return None

    # Post GraphQL internal relay args Handling
    def _populate_pv_args(self, record: dict, variables: dict) -> dict:
        """
        Return {pvName: domain} for internal Relay pv args in the discovered
        schema that are not already present in `variables`.

        """
        discovered = record.get("args") or {}
        absent = {}

        for name, domain in discovered.items():
            if not name.startswith("__relay_internal__pv__"):
                continue
            if name in variables:
                continue
            absent[name] = domain

        return absent

    # Csrf Token Handling
    def _get_csrf_token(self) -> str:
        """Return a cached dtsg token, fetching one from www.facebook.com if needed."""
        if self.csrf_token:
            return self.csrf_token

        self.progress("Fetching csrf_token ...")

        html = self.get("https://www.facebook.com", {
            "sec-fetch-dest": "document",
            "sec-fetch-mode": "navigate",
        }).text
        
        if self._login_state == LoginState.AUTHENTICATED:
            
            m = re.search(r'"DTSGInitialData",\[\],\{"token":"([^"]+)"', html)

            if not m:
                raise DtsgTokenFetchError("Could not find fb_dtsg")
        else:

            m = re.search(r'"LSD",\[\],\{"token":"([^"]+)"', html)
            
            if not m:
                raise LsdTokenFetchError("Could not find lsd")

        self.csrf_token = m.group(1)
        return self.csrf_token

    def _is_csrf_token_invalid(self, response) -> bool:
        """
        Return True if the response says 'Sorry, something went wrong'. (LOGIN)
        Return True if the response says 'Your request couldn't be processed'. (NON LOGIN)
        """
        text = response.text
        if not text.startswith("for (;;);"):
            return False
        try:
            data = json.loads(text.removeprefix("for (;;);"))
        except (json.JSONDecodeError, TypeError):
            return False
        return data.get("errorSummary") in ["Sorry, something went wrong", "Your request couldn't be processed"]

    def _extract_dtsg_from_response(self, response):
        """Return the dtsgToken from an error response, or None."""
        text = response.text
        if not text.startswith("for (;;);"):
            return None
        try:
            data = json.loads(text.removeprefix("for (;;);"))
        except (json.JSONDecodeError, TypeError):
            return None
        return data.get("dtsgToken")

    def _refresh_dtsg_from_response(self, response) -> bool:
        """Try to update the dtsg token from an error response. Returns True on success."""
        token = self._extract_dtsg_from_response(response)
        if token:
            self.csrf_token = token
            return True
        return False

    # Doc Id Resolution Handling
    def _resolve_doc_id(self, operation_name: str, reference_page_url: str) -> str:
        """
        Return the doc_id for the given operation, using caches where possible.
        Falls back to running the operation discovery flow.
        """
        # 1. global cache
        cached = self.operations.get(operation_name)
        if cached:
            doc_id = cached.get("docId")
            if doc_id:
                return doc_id

        # 2. discovery
        self.progress("Discovering doc_id ...")
        logger.info("Discovering doc_id for %s ...", operation_name)
        record = self.operation_discovery.discover_operation(reference_page_url, operation_name)

        doc_id = (record or {}).get("docId")
        if not doc_id:
            raise LookupError(
                f"Could not discover {operation_name!r} on {reference_page_url!r}"
            )
        self.operations[operation_name] = record
        self._save_state()
        return doc_id

    def _invalidate_doc_id(self, operation_name: str):
        """Drop a stale doc_id from both caches, and persist."""
        self.operations.pop(operation_name, None)
        self._save_state()

    # Auth Handling
    def _on_2fa(self) -> tuple[Literal["TOTP", "BACKUP_CODES"], str]:
        code = input("Enter 2FA code (6 digits otp/ backup code): ").strip().replace(" ", "")
        method = "TOTP" if code.isdigit() and len(code) == 6 else "BACKUP_CODES"
        return method, code
    
    def _sync_logged_in(self) -> None:
        c_user = self.session.cookies.get("c_user")
        if bool(c_user) and c_user.isdigit():
            self._login_state = LoginState.AUTHENTICATED
        elif self._login_state != LoginState.TWO_FACTOR_AUTHENTICATING:
            self._login_state = LoginState.UNAUTHENTICATED

    def _reauthenticate(self) -> None:
            if self.credentials is None:
                raise SessionExpiredError("Facebook Cookies are expired.")
            else:
                self._login_account()

    def reload_cookies(self):
        """Re-read the cookies file into the current session."""
        self.session.cookies.clear()
        self._load_cookies()

    def get(self, url, headers={}, params={}, priotize_auth=False):
        """
        GET a Facebook HTML page as a browser navigation.

        Not a GraphQL request. Overrides the session's ``Accept`` header so Facebook returns the HTML page instead of an XHR/worker payload.

        :param url: Page URL to fetch.
        :type url: str
        :return: The HTTP response.
        :rtype: requests.Response
        """
        headers["accept"]="text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,image/apng,*/*;q=0.8,application/signed-exchange;v=b3;q=0.7"
        
        response = self.session.get(
            url,
            headers=headers,
            params=params
        )

        if self.debug:
            self.debug_response(
                response=response,
            )

        self._sync_logged_in()
        if priotize_auth and self.login and (self._login_state == LoginState.UNAUTHENTICATED) and not self._in_login_state:
            self._reauthenticate()
            return self.get(url, headers, params, priotize_auth)
        
        return response


    def post(self, url, *, data=None, headers=None):
        """Generic HTTP POST."""
        data["__comet_req"] = 15
        data["__a"] = 1
        
        response = self.session.post(url, data=data, headers=headers)

        return response

    def post_graphql(self, operation_name, reference_page_url, variables, _retried_count=0):
        """
        Send a GraphQL request for the given operation.

        Looks up the doc_id (from cache or discovery), sends the full variables
        dict, and self-heals on doc-id rotation or dtsg rejection.
        """

        doc_id = self._resolve_doc_id(operation_name, reference_page_url)

        record = self.operations.get(operation_name) or {}
        pv_to_add = self._populate_pv_args(record, variables)

        for name, domain in pv_to_add.items():
            variables[name] = domain[0] if domain else None

        payload = {
            "doc_id": doc_id,
            "variables": json.dumps(variables),
        }

        csrf_token = self._get_csrf_token()

        if self.login and self._login_state in (LoginState.TWO_FACTOR_AUTHENTICATING, LoginState.AUTHENTICATED):
            payload["fb_dtsg"] = csrf_token

        self.progress(f"Sending FacebookGql Request ...")
        logger.info("Sending FacebookGql Request (%s)", operation_name)


        response = self.post(
            "https://web.facebook.com/api/graphql/", data=payload
        )


        if self.debug:
            self.debug_response(
                response,
                operation_name,
                doc_id,
            )

        self._sync_logged_in()
        if self.login and (self._login_state == LoginState.UNAUTHENTICATED) and not self._in_login_state:
            self._reauthenticate()
            return self.post_graphql(
                operation_name,
                reference_page_url,
                variables,
                _retried_count=_retried_count,
            )

        reason = self._classify_error(response)

        # --- schema changed: not recoverable ---
        if reason == "schema":
            
            logger.error(
                "GraphQL schema changed for %s — variables no longer match",
                operation_name,
            )
            raise SchemaChangedError(
                f"Facebook GraphQL schema for {operation_name!r} required variables no longer match. "
                f"Check for a new update of facebook-gql-scraper, or open an issue: "
                f"https://github.com/XD-MHLOO/facebook-gql-scraper/issues"
            )

        # --- doc-id rotation ---
        if reason == "doc_id":
            if _retried_count >= 1:
                raise DocIdStillInvalidError(
                    f"'{operation_name}' doc id still invalid after re-discovery."
                )
            self.progress("Facebook rotated the doc_id. Re-discovering ...")
            logger.info("doc_id invalid for %s", operation_name)
            self._invalidate_doc_id(operation_name)

            return self.post_graphql(
                operation_name,
                reference_page_url,
                variables,
                _retried_count=_retried_count + 1,
            )

        if reason == "rate_limit":
            raise RateLimitExceededError(
                "'Facebook rate limit exceeded."
            )
        if reason == "login_required":
            raise LoginRequiredError(
                "Login required: Facebook restricts access to this data to authenticated users."
            )

        # --- dtsg rejection ---
        if self._is_csrf_token_invalid(response):
            if _retried_count >= 1:
                if (self._login_state == LoginState.AUTHENTICATED):
                    raise DtsgTokenStillInvalidError(
                        "still invalid after using a new fb_dstg token."
                    )
                
            self.csrf_token = None
            if (self._login_state == LoginState.AUTHENTICATED):
                self.progress("Refreshing fb_dtsg token ...")
                logger.info("Facebook rejected fb_dtsg, refreshing from error response")

                refreshed = self._refresh_dtsg_from_response(response)
                if not refreshed and self._get_csrf_token() is None:
                    raise DtsgTokenFetchError("Failed to refetch a new fb_dtsg token.")

            return self.post_graphql(
                operation_name,
                reference_page_url,
                variables,
                _retried_count=_retried_count + 1,
            )

        # --- soft failure: rate-limit / transient server glitch ---
        if reason == "empty_node":
            if _retried_count >= 10:
                raise EmptyNodeError(
                    f"'{operation_name}' still returns empty data after "
                    f"{_retried_count} retries. Possible transient server error."
                )
            self.progress("Facebook returned empty node. Retrying with backoff ...")
            logger.info("empty node response for %s — retrying", operation_name)

            return self.post_graphql(
                operation_name,
                reference_page_url,
                variables,
                _retried_count=_retried_count + 1,
            )

        return response

    def post_ajax_navigation(self, user_id, collection_name):
        """POST to a Facebook /ajax/navigation endpoint"""
        data = {
            "route_url": f"/profile.php?id={user_id}&sk={collection_name}",
            "lsd": self._get_csrf_token()
        }

        response = self.post("https://web.facebook.com/ajax/navigation/", data=data)
        if self.debug:
            self.debug_response(
                response=response,
            )
        return response

    def parse_graphql_response(self, raw):
        obj = consolidate_jsonl(raw)

        if obj is None:
            return None

        parsed = parse_facebook_payload(obj)

        if parsed is None:
            return None

        return parsed

    def _login_account(self):
        self._in_login_state = True

        try:
            def get_checkpoint(res):
                for c in res.cookies:
                    if c.name == "checkpoint":
                        return c.value
                return None

            def load_captcha_props(captcha_type, consent_param, response, text_captcha_image_uri = None, captcha_audio_uri = None) -> CaptchaProps:

                if captcha_type == "ARKOSE_CAPTCHA":
                    iframe_url = "https://www.fbsbx.com/captcha/arkose/iframe"
                    config_name = "pre_authentication_arkose_captcha_config"
                    response = self.get(
                        iframe_url,
                        params={
                            "referer": "https://www.facebook.com",
                            "locale": "en_GB",
                            "theme": "base",
                            "captcha_client_config_name": config_name,
                            "__cci": consent_param,
                        },
                    )
                    soup = BeautifulSoup(response.text, "html.parser")
                
                    surl = "https://meta-api.arkoselabs.com"
                    srcs = [
                        tag["src"]
                        for tag in soup.find_all("script", src=True)
                        if tag["src"].startswith(surl)
                    ]
                    m = re.search(r"/v2/([0-9a-fA-F-]{36})/api\.js", srcs[0]) if srcs else None
                    return CaptchaProps(
                        captcha_type=captcha_type,
                        user_agent=self.user_agent,
                        response=response,
                        consent_param=consent_param,
                        iframe_url=iframe_url,
                        pk=m.group(1) if m else None,
                        surl=surl,
                    )

                if captcha_type ==  "GOOGLE_RECAPTCHA":
                    iframe_url = "https://www.fbsbx.com/captcha/recaptcha/iframe"
                    config_name = "pre_authentication_google_recaptcha_config"
                    response = self.get(
                        iframe_url,
                        params={
                            "referer": "https://www.facebook.com",
                            "locale": "en_GB",
                            "theme": "base",
                            "captcha_client_config_name": config_name,
                            "__cci": consent_param,
                        },
                    )
                    soup = BeautifulSoup(response.text, "html.parser")
                    div = soup.find("div", class_="g-recaptcha")
                    return CaptchaProps(
                        captcha_type=captcha_type,
                        user_agent=self.user_agent,
                        response=response,
                        consent_param=consent_param,
                        iframe_url=iframe_url,
                        sitekey=div.get("data-sitekey") if div else None,
                        action=div.get("data-action") if div else None,
                    )

                return CaptchaProps(
                    captcha_type=captcha_type,
                    user_agent=self.user_agent,
                    response=response,
                    image_bytes = self.get(text_captcha_image_uri).content,
                    mp3_bytes = self.get(captcha_audio_uri).content,
                )
                

            def verify_captcha(captcha_type, token, encrypted_context, persist_data=None) -> tuple[requests.Response, ParserCaptchaRes]:
                if captcha_type == "ARKOSE_CAPTCHA":
                    gql = UseTwoStepVerificationArkoseCaptchaValidateGraderMutationGraphQL(self)
                    res = gql.send(user_agent=self.user_agent, captcha_response=token,
                                encryptedContext=encrypted_context)
                elif captcha_type == "GOOGLE_RECAPTCHA":
                    gql = UseTwoStepVerificationGoogleReCaptchaValidateGraderMutationGraphQL(self)
                    res = gql.send(user_agent=self.user_agent, captcha_response=token,
                                encryptedContext=encrypted_context)
                else: # TEXT_CAPTCHA
                    gql = UseTwoStepVerificationTextCaptchaValidateCodeMutationGraphQL(self)
                    res = gql.send(user_agent=self.user_agent, captcha_response=token,
                            encryptedContext=encrypted_context, persist_data=persist_data)

                parsed: ParserCaptchaRes = self.parse_graphql_response(res.text).parsed_data

                return res, parsed

            identifier, password = self.credentials

            self.progress(f"Logging in account: {identifier}")

            # Get Pre-Login Info
            caa_login_form_graphql = CAAFetaAYMHPasswordEntryQueryGraphQL(self)
            res_caa_login_form_graphql = caa_login_form_graphql.send()
            parsed_caa_login_form_graphql: ParserCaaLoginForm = self.parse_graphql_response(res_caa_login_form_graphql.text).parsed_data

            # Login
            caa_login_web_graphql = UseCDSWebLoginMutationGraphQL(self)
            time.sleep(10) # increase chances to avoid triggering captcha, or at least easier captcha "TEXT_CAPTCHA"
            res_caa_login_web_graphql = caa_login_web_graphql.send(
                identifier=identifier, 
                password=password, 
                user_agent=self.user_agent,
                csrf_token=self.csrf_token,
                lgnrnd=parsed_caa_login_form_graphql.lgnrnd,
                public_key=parsed_caa_login_form_graphql.public_key,
                key_id=parsed_caa_login_form_graphql.key_id,
            )
            parsed_caa_login_web_graphql: ParserCaaLoginWeb= self.parse_graphql_response(res_caa_login_web_graphql.text).parsed_data

            # Solve Challenge (2FA, CAPTCHA)
            checkpoint = get_checkpoint(res_caa_login_web_graphql)
            redirect_uri = parsed_caa_login_web_graphql.redirect_uri
            
            qs = parse_qs(urlparse(redirect_uri).query)
            if self._login_state == LoginState.UNAUTHENTICATED and "encrypted_context" not in qs:
                raise InvalidCredentialsError(
                    f"Login credential incorrect for {identifier!r}"
                )
            is_2fa_enabled = False
            while (self._login_state == LoginState.UNAUTHENTICATED):

                qs = parse_qs(urlparse(redirect_uri).query)

                encrypted_context = qs["encrypted_context"][0]
                checkpoint_response = self.get(redirect_uri)
                
                m = re.search(r'"xfb_two_factor_login_default_method":{"method":{"method":"([^"]+)"', checkpoint_response.text)
                xfb_two_factor_login_default_method = m.group(1)
                
                self.progress(
                    f"Login Challenge type: {xfb_two_factor_login_default_method}"
                )
                m = re.search(r'"consent_param":"([^"]+)"', checkpoint_response.text)
                consent_param = m.group(1)

                # Captcha Challenge
                if xfb_two_factor_login_default_method in ("ARKOSE_CAPTCHA", "GOOGLE_RECAPTCHA", "TEXT_CAPTCHA"):

                    if self._on_captcha is None:
                        raise CaptchaRequiredError(
                            f"Facebook requires a captcha ({xfb_two_factor_login_default_method}) but no on_captcha handler was provided. "
                            f"Pass on_captcha=your_solver to FacebookContext(...) to handle it."
                        )
                    
                    captcha_verified = False
                    captcha_rejected = False


                    text_captcha_image_uri = None
                    captcha_audio_uri = None
                    persist_data = None
                    
                    if xfb_two_factor_login_default_method == "TEXT_CAPTCHA":
                        m = re.search(r'"text_captcha_image_uri":"([^"]+)"', checkpoint_response.text)
                        text_captcha_image_uri = m.group(1).replace(r"\/", "/")
                        
                        m = re.search(r'"captcha_audio_uri":"([^"]+)"', checkpoint_response.text)
                        captcha_audio_uri = m.group(1).replace(r"\/", "/")

                        m = re.search(r'"captcha_persist_data":"([^"]+)"', checkpoint_response.text)
                        persist_data = m.group(1)

                    for attempt in range(1, self.max_captcha_attempts + 1):

                        self.progress(
                            f"Solving {xfb_two_factor_login_default_method} "
                            f"({attempt}/{self.max_captcha_attempts} max attempts)"
                        )

                        # Obtain fresh CAPTCHA properties
                            
                        props = load_captcha_props(
                            xfb_two_factor_login_default_method,
                            consent_param,
                            checkpoint_response,
                            text_captcha_image_uri,
                            captcha_audio_uri,
                        )

                        # Request token
                        token = self._on_captcha(props)

                        if not token:
                            self.progress("CAPTCHA solver returned no token")
                            continue
                        
                        res, parsed = verify_captcha(
                            xfb_two_factor_login_default_method,
                            token,
                            encrypted_context,
                            persist_data
                        )

                        checkpoint = get_checkpoint(res)
                        redirect_uri = parsed.redirect_uri

                        qs = parse_qs(urlparse(redirect_uri).query)

                        if "encrypted_context" not in qs:
                            captcha_rejected = True
                            self.progress("CAPTCHA token was rejected")

                            if xfb_two_factor_login_default_method == "TEXT_CAPTCHA":

                                renew_text_captcha_graphql = UseTwoStepVerificationTextCaptchaNewCodeMutationGraphQL(self)
                                res_renew_text_captcha_graphql =  renew_text_captcha_graphql.send(encryptedContext=encrypted_context, persist_data=persist_data)
                                parsed_renew_text_captcha_graphql: ParserTextCaptchaRenewRes = self.parse_graphql_response(res_renew_text_captcha_graphql.text).parsed_data
                                text_captcha_image_uri = parsed_renew_text_captcha_graphql.text_captcha_image_uri
                                captcha_audio_uri = parsed_renew_text_captcha_graphql.captcha_audio_uri
                                persist_data = parsed_renew_text_captcha_graphql.captcha_persist_data
                            continue

                        # Verification succeeded
                        captcha_verified = True
                        break

                    if not captcha_verified:
                        if captcha_rejected:
                            raise CaptchaRejectedError(
                                f"Facebook rejected the CAPTCHA token after "
                                f"{self.max_captcha_attempts} attempts"
                            )

                        raise CaptchaFailedToSolveError(
                            f"CAPTCHA solver failed to provide a token after "
                            f"{self.max_captcha_attempts} attempts"
                        )


                # 2FA Challenge
                elif xfb_two_factor_login_default_method == "TOTP":
                    is_2fa_enabled = True 

                    fb_dtsg = json.loads(unquote(checkpoint))["n"]
                    self.csrf_token = fb_dtsg
                    self._login_state = LoginState.TWO_FACTOR_AUTHENTICATING

                    two_factor_login_graphql = UseTwoFactorLoginValidateCodeMutationGraphQL(self)

                    for attempt in range(1, self.max_2fa_attempts + 1):
                        method, otp = self._on_2fa()
                        res = two_factor_login_graphql.send(
                            method=method,
                            otp=otp,
                            encryptedContext=encrypted_context,
                            user_agent=self.user_agent,
                        )
                        parsed = self.parse_graphql_response(res.text).parsed_data
                        if parsed.is_code_valid:
                            break

                        self.progress(
                            f"Incorrect 2FA code ({attempt}/{self.max_2fa_attempts}) attempts"
                        )
                    else:
                        raise TwoFactorAuthenticationError(
                            f"2FA failed after {self.max_2fa_attempts} attempts"
                        )
                    
                else:
                    raise UnsupportedChallengeError(
                        f"Unsupported challenge method: {xfb_two_factor_login_default_method}"
                    )
                
            self.progress("Successfully Logged in")
            self.csrf_token = None # New csrf Token needed
            self._save_cookies()

            if is_2fa_enabled:
                remember_device_graphql = useTwoFactorLoginRememberBrowserMutationGraphQL(self)
                remember_device_graphql.send()
        finally:
            self._in_login_state = False

    # def _logout_account(self):
    #     logout_info_graphql = CometProfileSwitcherListQueryGraphQL(self)
    #     res_logout_info_graphql = logout_info_graphql.send()
    #     parsed_logout_info_graphql:  ParserLogOutInfo = self.parse_graphql_response(res_logout_info_graphql.text).parsed_data

    #     self.session.post("https://web.facebook.com/logout.php", data={
    #         "h": parsed_logout_info_graphql.logout_hash,
    #         "ref": "mb",
    #     })

    # ------------------------------------------------------------------
    # Debug saving
    # ------------------------------------------------------------------

    def debug_response(self, response, operation_name = None, doc_id = None):
        """Save a GraphQL response together with request/response information."""

        os.makedirs(self.debug_dir, exist_ok=True)
        get_debug_dir = os.path.join(self.debug_dir, "GET")
        os.makedirs(get_debug_dir, exist_ok=True)
        post_debug_dir = os.path.join(self.debug_dir, "POST")
        os.makedirs(post_debug_dir, exist_ok=True)

        if operation_name is None and doc_id is None:
            debug_data = {
                "request": {
                    "url": response.request.url,
                    "method": response.request.method,
                    "headers": dict(response.request.headers),
                    "cookies": self.session.cookies.get_dict(),
                    "body": response.request.body if response.request.body else None,
                },
                "response": {
                    "status_code": response.status_code,
                    "reason": response.reason,
                    "url": response.url,
                    "headers": dict(response.headers),
                    "body": response.text
                },
            }

            filepath_parsed = os.path.join(get_debug_dir, f"{quote(response.request.url, safe='')[:50]}.json")
            
            with open(filepath_parsed, "w", encoding="utf-8") as f:
                json.dump(debug_data, f, indent=2, ensure_ascii=False, default=json_default)

            return


        filepath_raw = os.path.join(post_debug_dir, f"{operation_name}_{doc_id}_raw.txt")

        with open(filepath_raw, "w", encoding="utf-8") as f:
            f.write(response.text)

        post_data = response.request.body or ""

        # requests may give us bytes here
        if isinstance(post_data, bytes):
            post_data = post_data.decode("utf-8", errors="replace")

        form = parse_qs(post_data, keep_blank_values=True)

        variables_raw = form.get("variables", [None])[0]

        try:
            variables = json.loads(variables_raw) if variables_raw else None
        except json.JSONDecodeError:
            variables = variables_raw

        consolidated_json = consolidate_jsonl(response.text)

        filepath_consolidated = os.path.join(post_debug_dir, f"{operation_name}_{doc_id}_consolidated.json")

        with open(filepath_consolidated, "w", encoding="utf-8") as f:
            json.dump(consolidated_json, f, indent=2, ensure_ascii=False)

        parsed = None

        if consolidated_json is not None:
            # ---- 4. Noise removal (only if consolidate succeeded) ----
            noise_removed_json = remove_raw_facebook_json_noise(consolidated_json)
            filepath_cleaned = os.path.join(post_debug_dir, f"{operation_name}_{doc_id}_cleaned.json")

            with open(filepath_cleaned, "w", encoding="utf-8") as f:
                json.dump(noise_removed_json, f, indent=2, ensure_ascii=False)

            # ---- 5. Parse (only if consolidate succeeded) ----
            try:
                parsed = parse_facebook_payload(consolidated_json)
            except Exception as e:
                logger.info(f"Parsed failed: {e}")
                parsed = None
        else:
            logger.warning(
                "Failed to consolidate (%s); saving request/response only.", operation_name
            )

        debug_data = {
            "request": {
                "url": response.request.url,
                "method": response.request.method,
                "headers": dict(response.request.headers),
                "cookies": self.session.cookies.get_dict(),
                "body": response.request.body if response.request.body else None,
                "variables": variables,
            },
            "response": {
                "status_code": response.status_code,
                "reason": response.reason,
                "url": response.url,
                "headers": dict(response.headers),
                "parsed": parsed,
            },
        }

        filepath_parsed = os.path.join(post_debug_dir, f"{operation_name}_{doc_id}_parsed.json")

        with open(filepath_parsed, "w", encoding="utf-8") as f:
            json.dump(debug_data, f, indent=2, ensure_ascii=False, default=json_default)

        logger.info("GraphQL debug data saved: %s", filepath_parsed)


class FacebookGraphQL:
    OPERATION_NAME: str = None
    REFERENCE_PAGE_URL: str = None
    VARIABLES: dict = None

    def __init__(self, context: FacebookContext):
        self.context = context

    def send(self, variables):
        return self.context.post_graphql(
            operation_name=self.OPERATION_NAME,
            reference_page_url=self.REFERENCE_PAGE_URL,
            variables=variables,
        )


class ProfileCometAboutAppSectionQueryGraphQL(FacebookGraphQL):
    """Profile About tab — sections and collections for a user's About page."""

    OPERATION_NAME = "ProfileCometAboutAppSectionQuery"
    REFERENCE_PAGE_URL = "https://www.facebook.com/ajax/bootloader-endpoint/?modules=ProfileCometAboutTabRoot.react"

    VARIABLES = {
        "appSectionFeedKey": None,
        "collectionToken": None,
        "pageID": None,
        "rawSectionToken": None,
        "scale": 1,
        "sectionToken": None,
        "showReactions": True,
        "userID": None,
    }

    def send(self, userId: str, sectionToken: str, collectionToken: str):
        variables = dict(self.VARIABLES)
        variables["userID"] = userId
        variables["pageID"] = userId
        variables["sectionToken"] = sectionToken
        variables["collectionToken"] = collectionToken
        return super().send(variables)


class ProfileCometHeaderQueryGraphQL(FacebookGraphQL):
    """
    Profile header — basic profile info and the collection IDs used to
    navigate the user's profile tabs (About, Followers, Photos, Reels, etc.).
    """

    OPERATION_NAME = "ProfileCometHeaderQuery"
    REFERENCE_PAGE_URL = "https://www.facebook.com/ajax/bootloader-endpoint/?modules=ProfileCometHeader.react"

    VARIABLES = {
        "isViewingSelf": False,
        "scale": 1,
        "selectedID": None,
        "selectedSpaceType": "profile",
        "shouldUseFXIMProfilePicEditor": False,
        "userID": None,
    }

    def send(self, userId: str):
        variables = dict(self.VARIABLES)
        variables["userID"] = userId
        variables["selectedID"] = userId
        return super().send(variables)


class ProfileCometAppCollectionListRendererPaginationQueryGraphQL(FacebookGraphQL):
    """Timeline app collection — followers, followees, friends, or photos, paginated."""

    OPERATION_NAME = (
        "ProfileCometAppCollectionListRendererPaginationQuery"
    )
    REFERENCE_PAGE_URL = "https://www.facebook.com/ajax/bootloader-endpoint/?modules=ProfileCometAppCollectionListRenderer.react"

    VARIABLES = {
        "count": 8,
        "cursor": None,
        "scale": 1,
        "search": None,
        "id": None,
    }

    def send(self, collectionId: str, cursor: str = None):
        variables = dict(self.VARIABLES)
        variables["id"] = collectionId
        variables["cursor"] = cursor
        return super().send(variables)


class ProfileCometAppCollectionReelsRendererPaginationQueryGraphQL(FacebookGraphQL):
    """Timeline app collection — reels with fuller video metadata, paginated."""

    OPERATION_NAME = (
        "ProfileCometAppCollectionReelsRendererPaginationQuery"
    )
    REFERENCE_PAGE_URL = "https://www.facebook.com/ajax/bootloader-endpoint/?modules=ProfileCometAppCollectionReelsRenderer.react"

    VARIABLES = {
        "count": 10,
        "cursor": None,
        "renderLocation": None,
        "scale": 1,
        "useDefaultActor": False,
        "id": None,
    }

    def send(self, collectionId: str, cursor: str = None):
        variables = dict(self.VARIABLES)
        variables["id"] = collectionId
        variables["cursor"] = cursor
        return super().send(variables)

class ProfileCometDirectoryAuthenticityModalQueryGraphQL(FacebookGraphQL):
    """Page Details"""

    OPERATION_NAME = (
        "ProfileCometDirectoryAuthenticityModalQuery"
    )
    REFERENCE_PAGE_URL = "https://www.facebook.com/ajax/bootloader-endpoint/?modules=ProfileCometDirectoryHeaderTopRow.react"

    VARIABLES = {
        "scale": 1,
        "userID": None,
    }

    def send(self, userId: str):
        variables = dict(self.VARIABLES)
        variables["userID"] = userId
        return super().send(variables)

class ProfileCometTimelineFeedRefetchQueryGraphQL(FacebookGraphQL):
    """Profile timeline — the user's own posts, paginated."""

    OPERATION_NAME = "ProfileCometTimelineFeedRefetchQuery"
    REFERENCE_PAGE_URL = "https://www.facebook.com/ajax/bootloader-endpoint/?modules=ProfileCometTimeline.react"

    VARIABLES = {
        "afterTime": None,
        "beforeTime": None,
        "count": 2,
        "cursor": None,
        "feedLocation": "TIMELINE",
        "feedbackSource": 0,
        "focusCommentID": None,
        "id": None,
        "memorializedSplitTimeFilter": None,
        "omitPinnedPost": True,
        "postedBy": {"group": "OWNER"},
        "privacy": None,
        "privacySelectorRenderLocation": "COMET_STREAM",
        "referringStoryRenderLocation": None,
        "renderLocation": "timeline",
        "run_with_continuation_key": True,
        "scale": 1,
        "stream_count": 1,
        "taggedInOnly": None,
        "trackingCode": None,
        "useDefaultActor": False,
    }

    def send(
        self,
        userId: str,
        cursor: str = None,
        afterTime: str = None,
        beforeTime: str = None,
    ):
        variables = dict(self.VARIABLES)
        variables["id"] = userId
        variables["cursor"] = cursor
        if afterTime is not None:
            dt = datetime.strptime(afterTime, "%Y-%m-%d %H:%M:%S").replace(
                tzinfo=timezone.utc
            )
            variables["afterTime"] = int(dt.timestamp())
        if beforeTime is not None:
            dt = datetime.strptime(beforeTime, "%Y-%m-%d %H:%M:%S").replace(
                tzinfo=timezone.utc
            )
            variables["beforeTime"] = int(dt.timestamp())
        return super().send(variables)


class CometSinglePostDialogContentQueryGraphQL(FacebookGraphQL):
    """Single post detail — full post content, comments, reactions."""

    OPERATION_NAME = "CometSinglePostDialogContentQuery"
    REFERENCE_PAGE_URL = "https://www.facebook.com/ajax/bootloader-endpoint/?modules=CometSinglePostDialogContent.react"
    VARIABLES = {
        "feedbackSource": 2,
        "feedLocation": "POST_PERMALINK_DIALOG",
        "focusCommentID": None,
        "privacySelectorRenderLocation": "COMET_STREAM",
        "renderLocation": "permalink",
        "referringStoryRenderLocation": None,
        "scale": 1,
        "shouldChangeNodeFieldName": True,
        "storyID": None,
        "useDefaultActor": False,
    }

    def send(self, postId: str, postType: Literal["user_post", "group_post"]= "user_post", userId: str = "1"):
        variables = dict(self.VARIABLES)
        if postType == "user_post":
            story_id = f"S:_I{userId}:{postId}:{postId}"
            variables["referringStoryRenderLocation"] = "timeline"
        elif postType == "group_post":
            story_id = f"S:_I{userId}:VK:{postId}"
            variables["referringStoryRenderLocation"] = "group"
        else:
            raise ValueError(f"Unknown post type: {postType!r}")
        variables["storyID"] = base64.b64encode(story_id.encode()).decode()
        return super().send(variables)


class CommentsListComponentsPaginationQueryGraphQL(FacebookGraphQL):
    """Post comments — top-level comments, paginated."""

    OPERATION_NAME = "CommentsListComponentsPaginationQuery"
    REFERENCE_PAGE_URL = "https://www.facebook.com/ajax/bootloader-endpoint/?modules=CometUFICommentListRendererForCommentsAPIMediaViewer.react"

    VARIABLES = {
        "commentsAfterCount": None,
        "commentsAfterCursor": None,
        "commentsBeforeCount": None,
        "commentsBeforeCursor": None,
        "commentsIntentToken": "REVERSE_CHRONOLOGICAL_UNFILTERED_INTENT_V1",
        "feedLocation": "POST_PERMALINK_DIALOG",
        "focusCommentID": None,
        "id": None,
        "scale": 1,
        "targetDialect": None,
        "useDefaultActor": False,
    }

    def send(self, feedbackId: str, commentsAfterCursor: str = None):
        variables = dict(self.VARIABLES)
        variables = dict(self.VARIABLES)
        variables["id"] = feedbackId
        if commentsAfterCursor is not None:
            variables["commentsAfterCount"] = -1
            variables["commentsAfterCursor"] = commentsAfterCursor
        return super().send(variables)


class Depth1CommentsListPaginationQueryGraphQL(FacebookGraphQL):
    """Comment replies — first-level replies to a comment, paginated."""

    OPERATION_NAME = "Depth1CommentsListPaginationQuery"
    REFERENCE_PAGE_URL = "https://www.facebook.com/ajax/bootloader-endpoint/?modules=CometUFICommentListRendererForCommentsAPIMediaViewer.react"
    VARIABLES = {
        "clientKey": None,
        "expansionToken": None,
        "feedLocation": "POST_PERMALINK_DIALOG",
        "focusCommentID": None,
        "id": None,
        "repliesAfterCount": None,
        "repliesAfterCursor": None,
        "repliesBeforeCount": None,
        "repliesBeforeCursor": None,
        "scale": 1,
        "useDefaultActor": False,
    }

    def send(
        self,
        feedbackId: str,
        expansionToken: str,
        repliesAfterCursor: str = None,
    ):
        variables = dict(self.VARIABLES)
        variables["id"] = feedbackId
        variables["expansionToken"] = expansionToken
        if repliesAfterCursor is not None:
            variables["repliesAfterCount"] = -1
            variables["repliesAfterCursor"] = repliesAfterCursor
        return super().send(variables)


class CometUFIReactionsDialogTabContentRefetchQueryGraphQL(FacebookGraphQL):
    """Post and comment reactors — list of users who reacted, paginated."""

    OPERATION_NAME = (
        "CometUFIReactionsDialogTabContentRefetchQuery"
    )
    REFERENCE_PAGE_URL = "https://www.facebook.com/ajax/bootloader-endpoint/?modules=CometUFIReactionsDialog.react"

    VARIABLES = {
        "count": 10,
        "cursor": None,
        "feedbackTargetID": None,
        "id": None,
        "reactionID": None,
        "scale": 1,
    }

    def send(
        self,
        feedbackId: str,
        reactionID: str = None,
        cursor: str = None,
    ):
        variables = dict(self.VARIABLES)
        variables["feedbackTargetID"] = feedbackId
        variables["id"] = feedbackId
        if reactionID is not None:
            variables["reactionID"] = reactionID
        if cursor is not None:
            variables["cursor"] = cursor
        return super().send(variables)


class CometHovercardQueryRendererQueryGraphQL(FacebookGraphQL):
    """Profile or group hovercard — lightweight summary card."""

    OPERATION_NAME = "CometHovercardQueryRendererQuery"
    REFERENCE_PAGE_URL = "https://www.facebook.com/ajax/bootloader-endpoint/?modules=CometHovercardQueryRenderer.react"

    VARIABLES = {
        "actionBarRenderLocation": "WWW_COMET_HOVERCARD",
        "context": "GROUP",
        "entityID": None,
        "groupID": None,
        "scale": 1,
    }

    def send(self, groupId: str):
        variables = dict(self.VARIABLES)
        variables["entityID"] = groupId
        variables["groupID"] = groupId
        return super().send(variables)


class CometGroupAboutRootQueryGraphQL(FacebookGraphQL):
    """Group About page — description, privacy, member count, created time."""

    OPERATION_NAME = "CometGroupAboutRootQuery"
    REFERENCE_PAGE_URL = "https://www.facebook.com/ajax/bootloader-endpoint/?modules=CometGroupAboutRoot.react"

    VARIABLES = {"groupID": None, "scale": 1}

    def send(self, groupId: str):
        variables = dict(self.VARIABLES)
        variables["groupID"] = groupId
        return super().send(variables)


class GroupsCometFeedRegularStoriesPaginationQueryGraphQL(FacebookGraphQL):
    """Group timeline — posts within a group, paginated."""

    OPERATION_NAME = (
        "GroupsCometFeedRegularStoriesPaginationQuery"
    )
    REFERENCE_PAGE_URL = "https://www.facebook.com/ajax/bootloader-endpoint/?modules=CometGroupDiscussionRoot.Success.react"

    VARIABLES = {
        "count": 3,
        "cursor": None,
        "feedLocation": "GROUP",
        "feedType": "DISCUSSION",
        "feedbackSource": 0,
        "filterTopicId": None,
        "focusCommentID": None,
        "id": None,
        "privacySelectorRenderLocation": "COMET_STREAM",
        "referringStoryRenderLocation": None,
        "renderLocation": "group",
        "scale": 1,
        "sortingSetting": "CHRONOLOGICAL",
        "stream_initial_count": 1,
        "useDefaultActor": False,
        "youthIntegrityHostID": None,
    }

    def send(self, groupId: str, cursor: str, sortingSetting: str = "CHRONOLOGICAL"):
        variables = dict(self.VARIABLES)
        variables["id"] = groupId
        variables["youthIntegrityHostID"] = groupId
        variables["sortingSetting"] = sortingSetting
        variables["cursor"] = cursor
        return super().send(variables)


class GroupsCometMembersPageNewMembersSectionRefetchQueryGraphQL(FacebookGraphQL):
    """Group members — list of members, paginated."""

    OPERATION_NAME = (
        "GroupsCometMembersPageNewMembersSectionRefetchQuery"
    )
    REFERENCE_PAGE_URL = "https://www.facebook.com/ajax/bootloader-endpoint/?modules=GroupsCometMembersSummaryTwoColumnWrapper.react"

    VARIABLES = {
        "count": 10,
        "cursor": None,
        "groupID": None,
        "id": None,
        "recruitingGroupFilterNonCompliant": False,
        "scale": 1,
    }

    def send(self, groupId: str, cursor: str = None):
        variables = dict(self.VARIABLES)
        variables["groupID"] = groupId
        variables["id"] = groupId
        variables["cursor"] = cursor
        return super().send(variables)


class SearchCometResultsPaginatedResultsQueryGraphQL(FacebookGraphQL):
    """Facebook SERP — profiles, posts, and groups matching a search query, paginated."""

    OPERATION_NAME = "SearchCometResultsPaginatedResultsQuery"
    REFERENCE_PAGE_URL = "https://www.facebook.com/ajax/bootloader-endpoint/?modules=SearchCometResultsInitialResults.react"

    VARIABLES = {
        "allow_streaming": False,
        "args": {
            "callsite": "COMET_GLOBAL_SEARCH",
            "config": {
                "exact_match": False,
                "high_confidence_config": None,
                "intercept_config": None,
                "sts_disambiguation": None,
                "watch_config": None,
            },
            "context": {"bsid": None, "tsid": None},
            "experience": {
                "client_defined_experiences": ["ADS_PARALLEL_FETCH"],
                "encoded_server_defined_params": None,
                "fbid": None,
                "type": "PEOPLE_TAB",
            },
            "filters": [],
            "text": None,
        },
        "count": 5,
        "cursor": None,
        "feedLocation": "SEARCH",
        "feedbackSource": 23,
        "fetch_filters": True,
        "focusCommentID": None,
        "locale": None,
        "privacySelectorRenderLocation": "COMET_STREAM",
        "referringStoryRenderLocation": None,
        "renderLocation": "search_results_page",
        "scale": 1,
        "stream_initial_count": 0,
        "useDefaultActor": False,
    }

    def send(
        self,
        text: str = "",
        filter_type: str = "all",
        exact_match: bool = False,
        cursor: str = None,
    ):
        variables = dict(self.VARIABLES)
        exp_type = "GLOBAL_SEARCH"
        filters = []
        if filter_type == "profile":
            exp_type = "PEOPLE_TAB"
        elif filter_type == "group":
            exp_type = "GROUPS_TAB"
        elif filter_type == "page":
            exp_type = "PAGES_TAB"
        elif filter_type == "post":
            filters = ['{"name":"merged_public_posts","args":""}']
        variables["args"] = {
            **self.VARIABLES["args"],
            "config": {**self.VARIABLES["args"]["config"], "exact_match": exact_match},
            "experience": {**self.VARIABLES["args"]["experience"], "type": exp_type},
            "filters": filters,
            "text": text,
        }
        variables["cursor"] = cursor
        return super().send(variables)


class CometMarketplaceSearchContentPaginationQueryGraphQL(FacebookGraphQL):
    """Marketplace search — listings matching a query, paginated."""

    OPERATION_NAME = (
        "CometMarketplaceSearchContentPaginationQuery"
    )
    REFERENCE_PAGE_URL = "https://www.facebook.com/ajax/bootloader-endpoint/?modules=CometMarketplaceSearchContent.react"
    VARIABLES = {
        "count": 24,
        "cursor": None,
        "params": {
            "bqf": {"callsite": "COMMERCE_MKTPLACE_WWW", "query": None},
            "browse_request_params": {
                "commerce_enable_local_pickup": True,
                "commerce_enable_shipping": True,
                "commerce_search_and_rp_available": True,
                "commerce_search_and_rp_category_id": [],
                "commerce_search_and_rp_condition": None,
                "commerce_search_and_rp_ctime_days": None,
                "filter_location_latitude": 35.656091,
                "filter_location_longitude": 139.736009,
                "filter_price_lower_bound": 0,
                "filter_price_upper_bound": 214748364700,
                "filter_radius_km": 500,
            },
            "custom_request_params": {
                "browse_context": None,
                "contextual_filters": [],
                "referral_code": None,
                "referral_ui_component": None,
                "saved_search_strid": None,
                "search_vertical": "C2C",
                "seo_url": None,
                "serp_landing_settings": {"virtual_category_id": ""},
                "surface": "SEARCH",
                "virtual_contextual_filters": [],
            },
        },
        "scale": 1,
    }

    def send(
        self,
        query: str,
        cursor: str = None,
        is_stock_available: bool = True,
        filter_location_latitude: float = 40.7128,
        filter_location_longitude: float = -74.0060,
        filter_price_lower_bound: int = 0,
        filter_price_upper_bound: int = 2147483647,
        filter_radius_km: int = 500,
        item_condition: str = None,  # new, used_like_new, used_good, used_fair,
        last_n_days: int = None,
        sort_by: str = None,  # PRICE_DESCEND, PRICE_ASCEND, CREATION_TIME_DESCEND, DISTANCE_ASCEND
    ):

        commerce_search_and_rp_ctime_days = None
        if last_n_days:
            today_utc = datetime.now(timezone.utc).date()
            ids = [
                (today_utc - timedelta(days=i) - date(1970, 1, 1)).days
                for i in range(last_n_days + 1)
            ]
            commerce_search_and_rp_ctime_days = ";".join(str(i) for i in ids)

        variables = dict(self.VARIABLES)
        variables["cursor"] = cursor
        variables["params"] = {
            **self.VARIABLES["params"],
            "bqf": {
                **self.VARIABLES["params"]["bqf"],
                "query": query,
            },
            "browse_request_params": {
                **self.VARIABLES["params"]["browse_request_params"],
                "commerce_search_and_rp_available": is_stock_available,
                "commerce_search_and_rp_condition": item_condition,
                "commerce_search_and_rp_ctime_days": commerce_search_and_rp_ctime_days,
                "filter_location_latitude": filter_location_latitude,
                "filter_location_longitude": filter_location_longitude,
                "filter_price_lower_bound": filter_price_lower_bound * 100,
                "filter_price_upper_bound": filter_price_upper_bound * 100,
                "filter_radius_km": filter_radius_km,
            },
        }
        if sort_by is not None:
            variables["params"]["browse_request_params"]["commerce_search_sort_by"] = (
                sort_by
            )

        return super().send(variables)


class MarketplacePDPContainerQueryGraphQL(FacebookGraphQL):
    """Marketplace product details page — listing fields and seller context."""

    OPERATION_NAME = "MarketplacePDPContainerQuery"
    REFERENCE_PAGE_URL = "https://www.facebook.com/ajax/bootloader-endpoint/?modules=MarketplacePDPContainer.react"

    VARIABLES = {
        "enableJobEmployerActionBar": False,
        "enableJobSeekerActionBar": False,
        "feedbackSource": 56,
        "feedLocation": "MARKETPLACE_MEGAMALL",
        "referralCode": "null",
        "referralSurfaceString": "search",
        "scale": 1,
        "shouldFetchLoggedOutSimilarListings": False,
        "targetId": None,
        "useDefaultActor": False,
    }

    def send(self, marketListingId: str):
        variables = dict(self.VARIABLES)
        variables["targetId"] = marketListingId
        return super().send(variables)


class MarketplacePDPC2CMediaViewerWithImagesQueryGraphQL(FacebookGraphQL):
    """Marketplace PDP media — photos and videos for a listing."""

    OPERATION_NAME = (
        "MarketplacePDPC2CMediaViewerWithImagesQuery"
    )
    REFERENCE_PAGE_URL = "https://www.facebook.com/ajax/bootloader-endpoint/?modules=MarketplacePDPPartnerListingComponent.react"

    VARIABLES = {"targetId": None}

    def send(self, marketListingId: str):
        variables = dict(self.VARIABLES)
        variables["targetId"] = marketListingId
        return super().send(variables)


class CometPhotoRootContentQueryGraphQL(FacebookGraphQL):
    """Media Post Details"""

    OPERATION_NAME = (
        "CometPhotoRootContentQuery"
    )
    REFERENCE_PAGE_URL = "https://www.facebook.com/ajax/bootloader-endpoint/?modules=CometPhotoRootContent.react"

    VARIABLES = {
        "feedbackSource": 65,
        "feedLocation": "COMET_MEDIA_VIEWER",
        "privacySelectorRenderLocation": "COMET_MEDIA_VIEWER",
        "renderLocation": "comet_media_viewer",
        "useDefaultActor": False,
        "isMediaset": True,
        "mediasetToken": None,
        "nodeID": None,
        "scale": 1,
        "focusCommentID": None,
        "glbFileURIHackToRenderAs3D_DO_NOT_USE": None,
    }

    def send(self, mediaPostId: str, postId: str = None):
        variables = dict(self.VARIABLES)
        variables["nodeID"] = mediaPostId
        if postId:
            variables["mediasetToken"] = f"pcb.{postId}"
        return super().send(variables)


class GroupsCometMediaPhotosTabGridQueryGraphQL(FacebookGraphQL):
    """Media Post Details"""

    OPERATION_NAME = (
        "GroupsCometMediaPhotosTabGridQuery"
    )
    REFERENCE_PAGE_URL = "https://www.facebook.com/ajax/bootloader-endpoint/?modules=GroupsCometPhotosRootQueryContainer.react"

    VARIABLES = {
        "count": 65,
        "cursor": None,
        "scale": 1,
        "id": None,
    }

    def send(self, groupId: str, cursor: str = None):
        variables = dict(self.VARIABLES)
        variables["id"] = groupId
        variables["cursor"] = cursor
        return super().send(variables)


class GroupsCometMediaVideosTabGridQueryGraphQL(FacebookGraphQL):
    """Media Post Details"""

    OPERATION_NAME = (
        "GroupsCometMediaVideosTabGridQuery"
    )
    REFERENCE_PAGE_URL = "https://www.facebook.com/ajax/bootloader-endpoint/?modules=GroupsCometVideosRootQueryContainer.react"

    VARIABLES = {
        "count": 65,
        "cursor": None,
        "scale": 1,
        "id": None,
    }

    def send(self, groupId: str, cursor: str = None):
        variables = dict(self.VARIABLES)
        variables["id"] = groupId
        variables["cursor"] = cursor
        return super().send(variables)

class AdLibraryMobileFocusedStateProviderRefetchQueryGraphQL(FacebookGraphQL):
    """Page Info"""

    OPERATION_NAME = (
        "AdLibraryMobileFocusedStateProviderRefetchQuery"
    )
    REFERENCE_PAGE_URL = "https://www.facebook.com/ajax/bootloader-endpoint/?modules=AdLibraryFoundationRoot.react"

    VARIABLES = {
        "activeStatus": "ALL", # ALL, ACTIVE , INACTIVE
        "adType": "ALL",
        "audienceTimeframe": "LAST_7_DAYS",
        "bylines": [],
        "collationToken": None,
        "contentLanguages": [],
        "countries": ["ALL"],
        "country": "ALL",
        "deeplinkAdID": None,
        "excludedIDs": [],
        "fetchPageInfo": True,
        "fetchSharedDisclaimers": True,
        "hasDeeplinkAdID": False,
        "isAboutTab": True,
        "isAudienceTab": False,
        "isLandingPage": False,
        "isTargetedCountry": False,
        "location": None,
        "mediaType": "ALL", # VIDEO, IMAGE, MEME, IMAGE_AND_MEME, NONE 
        "multiCountryFilterMode": None,
        "pageIDs": [],
        "potentialReachInput": [],
        "publisherPlatforms": [],
        "queryString": "",
        "regions": [],
        "searchType": None,
        "sessionID": None,
        "sortData": None,
        "source": None,
        "startDate": None,
        "v": None,
        "viewAllPageID": "0",
    }

    def send(self, query: str = "", pageId: str= "0", filter_active_status: str = "ALL", filter_country: str = "ALL", from_date: str = None, to_date: str = None, deeplinkAdID: str = None):
        variables = dict(self.VARIABLES)
        ## page info
        variables["viewAllPageID"] = pageId

        ## single ad
        if deeplinkAdID:
            variables["hasDeeplinkAdID"] = True
            variables["deeplinkAdID"] = deeplinkAdID

        ## page's ads info
        # ---- Resolve dates ----
        startDate = None
        if to_date is not None or  from_date is not None: 
            
            if to_date is None:
                to_date = date.today().isoformat()

            if from_date is None:
                to_dt = date.fromisoformat(to_date)
                try:
                    from_date = to_dt.replace(year=to_dt.year - 7).isoformat()
                except ValueError:  # Feb 29 -> non-leap year
                    from_date = to_dt.replace(year=to_dt.year - 7, day=28).isoformat()

            startDate = {
                "max": to_date,
                "min": from_date,
            }   
            
        variables["queryString"] = query
        variables["activeStatus"] = filter_active_status
        variables["countries"] = [filter_country]
        variables["country"] = filter_country
        variables["startDate"] = startDate

        return super().send(variables)


class AdLibrarySearchPaginationQueryGraphQL(FacebookGraphQL):
    """Advertisement Pagniated Search"""

    OPERATION_NAME = (
        "AdLibrarySearchPaginationQuery"
    )
    REFERENCE_PAGE_URL = "https://www.facebook.com/ajax/bootloader-endpoint/?modules=AdLibraryFoundationRoot.react"

    VARIABLES = {
        "activeStatus": "ACTIVE",
        "adType": "ALL",
        "bylines": [],
        "collationToken": None,
        "contentLanguages": [],
        "countries": ["ALL"],
        "cursor": None,
        "excludedIDs": [],
        "first": 30,
        "isTargetedCountry": False,
        "location": None,
        "mediaType": "ALL",
        "multiCountryFilterMode": None,
        "pageIDs": [],
        "potentialReachInput": [],
        "publisherPlatforms": [],
        "queryString": None,
        "regions": [],
        "searchType": "KEYWORD_UNORDERED",
        "sessionID": None,
        "sortData": {
            "direction": "DESCENDING",
            "mode": "SORT_BY_TOTAL_IMPRESSIONS",
        },
        "source": "NAV_HEADER",
        "startDate": None,
        "v": None,
        "viewAllPageID": "0",
    }

    def send(self, query: str = "", cursor: str = None, filter_page_id: str = "0", filter_active_status: str = "ALL", filter_country: str = "ALL", from_date: str = None, to_date: str = None ):

        # ---- Resolve dates ----
        startDate = None
        if to_date is not None or  from_date is not None: 
            
            if to_date is None:
                to_date = date.today().isoformat()

            if from_date is None:
                to_dt = date.fromisoformat(to_date)
                try:
                    from_date = to_dt.replace(year=to_dt.year - 7).isoformat()
                except ValueError:  # Feb 29 -> non-leap year
                    from_date = to_dt.replace(year=to_dt.year - 7, day=28).isoformat()

            startDate = {
                "max": to_date,
                "min": from_date,
            }   

        variables = dict(self.VARIABLES)
        variables["activeStatus"] = filter_active_status
        variables["queryString"] = query
        variables["cursor"] = cursor
        variables["countries"] = [filter_country]
        variables["startDate"] = startDate
        if filter_page_id:
            variables["searchType"] = "PAGE"
            variables["viewAllPageID"] = filter_page_id
        else:
            variables["searchType"] = "KEYWORD_UNORDERED"

        return super().send(variables)

class AdLibraryAdCollationDetailsQueryGraphQL(FacebookGraphQL):
    """Ads Collation Details"""

    OPERATION_NAME = (
        "AdLibraryAdCollationDetailsQuery"
    )
    REFERENCE_PAGE_URL = "https://www.facebook.com/ajax/bootloader-endpoint/?modules=AdLibraryFoundationRoot.react"

    VARIABLES = {
        "collationGroupID": None,
        "forwardCursor": None,
        "backwardCursor": None,
        "activeStatus": "ALL",
        "adType": "ALL",
        "bylines": [],
        "countries": ["ALL"],
        "location": None,
        "potentialReach": [],
        "publisherPlatforms": [],
        "regions": [],
        "sessionID": None,
        "startDate": None,
    }

    def send(self, collationGroupID: str, cursor: str = None):
        variables = dict(self.VARIABLES)
        variables["collationGroupID"] = collationGroupID
        variables["forwardCursor"] = cursor
        return super().send(variables)

class CAAFetaAYMHPasswordEntryQueryGraphQL(FacebookGraphQL):
    """Get Login Prerequisite Info"""

    OPERATION_NAME = (
        "CAAFetaAYMHPasswordEntryQuery"
    )
    REFERENCE_PAGE_URL = "https://www.facebook.com/ajax/bootloader-endpoint/?modules=CAAFetaAYMHPasswordDialog.react"

    VARIABLES = {
        "includePasskeyAuth":False,
        "passkeyUserId":None
    }

    def send(self):
        variables = dict(self.VARIABLES)
        return super().send(variables)

class UseCDSWebLoginMutationGraphQL(FacebookGraphQL):
    """Login"""

    OPERATION_NAME = (
        "useCDSWebLoginMutation"
    )
    REFERENCE_PAGE_URL = "https://www.facebook.com/ajax/bootloader-endpoint/?modules=CAALoginHomepageLoginFormBase.react"

    VARIABLES = {
        "input": {
            "actor_id": "0",
            "client_mutation_id": "1",
            "access_flow_version": "pre_mt_behavior",
            "account_recovery_entry_point": None,
            "app": "facebook",
            "auth_domain_data_key": None,
            "caa_login_request_extra_info": {
                "ab_test_data": "AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAB",
                "shared_prefs_data": None,
                "cuid": "",
                "guid": None,
                "jazoest": None,
                "lgndim": None,
                "lgnjs": None,
                "lgnrnd": None,
                "locale": "en_GB",
                "login_source": "comet_headerless_login",
                "lsd": None,
                "next": "",
                "prefill_contact_point": "",
                "prefill_source": "",
                "prefill_type": "",
                "skstamp": "",
                "timezone": None,
            },
            "credential_type": "password",
            "dyi_job_id": "",
            "enc_password": {
                "sensitive_string_value": None,
            },
            "event_request_id": None,
            "identifier": None,
            "ig_web_device_id": None,
            "initial_request_id": "1",
            "lids": None,
            "login_source": "COMET_HEADERLESS_LOGIN",
            "next": None,
            "passkey_payload": None,
            "password": {
                "sensitive_string_value": None,
            },
            "persistent": True,
            "query_params": "{}",
            "trusted_device_records": "{}",
            "use_uid_to_login": False,
            "waterfall_id": None,
        },
        "scale": 1,
    }

    def send(self, identifier: str, password: str, user_agent: str, csrf_token: str, lgnrnd: str, public_key: str, key_id: int):

        def encode_lgndim(width, height, aw, ah, depth=24):
            return base64.b64encode(
                json.dumps({
                    "w": width,
                    "h": height,
                    "aw": aw,
                    "ah": ah,
                    "c": depth
                }, separators=(",", ":")).encode()
            ).decode()


        sensitive_string_value = encrypt_password(public_key,key_id,password)

        variables = dict(self.VARIABLES)

        variables["input"]["caa_login_request_extra_info"]["shared_prefs_data"] = base64.b64encode(json.dumps(spoof_signals(user_agent=user_agent)).encode("utf-8")).decode("ascii")
        variables["input"]["caa_login_request_extra_info"]["guid"] = "f" + format(secrets.randbits(32), "08x") + format(secrets.randbits(32), "08x")
        variables["input"]["caa_login_request_extra_info"]["jazoest"] = "2" + str(sum(ord(c) for c in csrf_token))
        variables["input"]["caa_login_request_extra_info"]["lgndim"] = encode_lgndim(1536, 864, 1536, 816, 24)
        variables["input"]["caa_login_request_extra_info"]["lgnjs"] = str(int(time.time()))
        variables["input"]["caa_login_request_extra_info"]["lgnrnd"] = lgnrnd
        variables["input"]["caa_login_request_extra_info"]["lsd"] = csrf_token
        variables["input"]["caa_login_request_extra_info"]["timezone"] = str(-int(datetime.now().astimezone().utcoffset().total_seconds() / 60))
        variables["input"]["enc_password"]["sensitive_string_value"] = sensitive_string_value
        variables["input"]["identifier"] = identifier
        variables["input"]["event_request_id"] = str(uuid.uuid4())
        variables["input"]["password"]["sensitive_string_value"] = sensitive_string_value
        variables["input"]["waterfall_id"] = str(uuid.uuid4())

        return super().send(variables)

class UseTwoStepVerificationArkoseCaptchaValidateGraderMutationGraphQL(FacebookGraphQL):
    """Arkose Captcha Token Submit"""

    OPERATION_NAME = (
        "useTwoStepVerificationArkoseCaptchaValidateGraderMutation"
    )
    REFERENCE_PAGE_URL = "https://www.facebook.com/ajax/bootloader-endpoint/?modules=TwoStepVerificationRoot.react"

    VARIABLES = {
        "captcha_response": False,
        "encryptedContext": None,
        "shared_prefs_data": None,
    }

    def send(self, user_agent:str, captcha_response: str, encryptedContext:str):

        variables = dict(self.VARIABLES)
        variables["captcha_response"] = captcha_response
        variables["encryptedContext"] = encryptedContext
        variables["shared_prefs_data"] = base64.b64encode(json.dumps(spoof_signals(user_agent=user_agent)).encode("utf-8")).decode("ascii")
        return super().send(variables)

class UseTwoStepVerificationGoogleReCaptchaValidateGraderMutationGraphQL(FacebookGraphQL):
    """Google Recaptcha Captcha Token Submit"""

    OPERATION_NAME = (
        "useTwoStepVerificationGoogleReCaptchaValidateGraderMutation"
    )
    REFERENCE_PAGE_URL = "https://www.facebook.com/ajax/bootloader-endpoint/?modules=TwoStepVerificationRoot.react"

    VARIABLES = {
        "captcha_response": False,
        "encryptedContext": None,
        "shared_prefs_data": None,
    }

    def send(self, user_agent:str, captcha_response: str, encryptedContext:str):

        variables = dict(self.VARIABLES)
        variables["captcha_response"] = captcha_response
        variables["encryptedContext"] = encryptedContext
        variables["shared_prefs_data"] = base64.b64encode(json.dumps(spoof_signals(user_agent=user_agent)).encode("utf-8")).decode("ascii")
        return super().send(variables)

class UseTwoStepVerificationTextCaptchaValidateCodeMutationGraphQL(FacebookGraphQL):
    """Text Captcha Token Submit"""

    OPERATION_NAME = (
        "useTwoStepVerificationTextCaptchaValidateCodeMutation"
    )
    REFERENCE_PAGE_URL = "https://www.facebook.com/ajax/bootloader-endpoint/?modules=TwoStepVerificationRoot.react"

    VARIABLES = {
        "captcha_response": False,
        "encryptedContext": None,
        "persist_data": None,
        "is_web": True,
        "shared_prefs_data": None,
    }

    def send(self, user_agent:str, captcha_response: str, encryptedContext: str, persist_data: str):

        variables = dict(self.VARIABLES)
        variables["captcha_response"] = captcha_response
        variables["encryptedContext"] = encryptedContext
        variables["persist_data"] = persist_data
        variables["shared_prefs_data"] = base64.b64encode(json.dumps(spoof_signals(user_agent=user_agent)).encode("utf-8")).decode("ascii")
        return super().send(variables)

class UseTwoStepVerificationTextCaptchaNewCodeMutationGraphQL(FacebookGraphQL):
    """Text Captcha Token Renew"""

    OPERATION_NAME = (
        "useTwoStepVerificationTextCaptchaNewCodeMutation"
    )
    REFERENCE_PAGE_URL = "https://www.facebook.com/ajax/bootloader-endpoint/?modules=TwoStepVerificationRoot.react"

    VARIABLES = {
        "encrypted_context": None,
        "persist_data": None,
    }

    def send(self, encryptedContext: str, persist_data: str):

        variables = dict(self.VARIABLES)
        variables["encrypted_context"] = encryptedContext
        variables["persist_data"] = persist_data
        return super().send(variables)

# class CometProfileSwitcherListQueryGraphQL(FacebookGraphQL):
#     """Logged Out Query"""

#     OPERATION_NAME = (
#         "CometProfileSwitcherListQuery"
#     )
#     REFERENCE_PAGE_URL = "https://www.facebook.com/ajax/bootloader-endpoint/?modules=CometSettingsDropdownList.react"

#     VARIABLES = {
#         "enable_lar_eligibility_check": True,
#         "scale": 1,
#     }

#     def send(self):

#         variables = dict(self.VARIABLES)

#         return super().send(variables)

# class ConversationalSupport2FAChatExperienceQueryGraphQL(FacebookGraphQL):
#     """2FA Initiate"""

#     OPERATION_NAME = (
#         "ConversationalSupport2FAChatExperienceQuery"
#     )
#     REFERENCE_PAGE_URL = "https://www.facebook.com/ajax/bootloader-endpoint/?modules=ConversationalSupport2FAChatExperience.react"

#     VARIABLES = {
#         "request":{
#             "encrypted_context": None,
#             "existing_token": None,
#         }

#     }

#     def send(self, encryptedContext):

#         variables = dict(self.VARIABLES)
#         variables["encryptedContext"] = encryptedContext

#         return super().send(variables)

class UseTwoFactorLoginValidateCodeMutationGraphQL(FacebookGraphQL):
    """Submit OTP"""

    OPERATION_NAME = (
        "useTwoFactorLoginValidateCodeMutation"
    )
    REFERENCE_PAGE_URL = "https://www.facebook.com/ajax/bootloader-endpoint/?modules=TwoStepVerificationRoot.react"

    VARIABLES = {
        "code": {
            "sensitive_string_value": None
        },
        "method": "TOTP", # TOTP BACKUP_CODES WHATSAPP
        "flow": "TWO_FACTOR_LOGIN",
        "encryptedContext": None,
        "maskedContactPoint": None,
        "next_uri": None,
        "shared_prefs_data": None,
        "trust_this_device": None,
        "logging_data": None

    }

    def send(self, method: Literal["TOTP", "BACKUP_CODES"] , otp: str, encryptedContext: str, user_agent: str):

        variables = dict(self.VARIABLES)
        variables["method"] = method
        variables["code"]["sensitive_string_value"] = otp
        variables["encryptedContext"] = encryptedContext
        variables["shared_prefs_data"] = base64.b64encode(json.dumps(spoof_signals(user_agent=user_agent)).encode("utf-8")).decode("ascii")

        return super().send(variables)

# class TwoStepVerificationChallengePickerDialogQueryGraphQL(FacebookGraphQL):
#     """List 2FA methods"""

#     OPERATION_NAME = (
#         "TwoStepVerificationChallengePickerDialogQuery"
#     )
#     REFERENCE_PAGE_URL = "https://www.facebook.com/ajax/bootloader-endpoint/?modules=TwoStepVerificationRoot.react"

#     VARIABLES = {

#         "encryptedContext": None,
#     }

#     def send(self, encryptedContext: str):

#         variables = dict(self.VARIABLES)
#         variables["encryptedContext"] = encryptedContext

#         return super().send(variables)

# class UseTwoStepVerificationSendCodeMutationGraphQL(FacebookGraphQL):
#     """Trigger Send OTP"""

#     OPERATION_NAME = (
#         "useTwoStepVerificationSendCodeMutation"
#     )
#     REFERENCE_PAGE_URL = "https://www.facebook.com/ajax/bootloader-endpoint/?modules=TwoStepVerificationRoot.react"

#     VARIABLES = {

#         "encryptedContext": None,
#         "challenge": None, # WHATSAPP SMS
#         "maskedContactPoint": "",
#     }

#     def send(self, challenge: str, encryptedContext: str):

#         variables = dict(self.VARIABLES)
#         variables["challenge"] = challenge
#         variables["encryptedContext"] = encryptedContext

#         return super().send(variables)

class useTwoFactorLoginRememberBrowserMutationGraphQL(FacebookGraphQL):
    """Remember Device"""

    OPERATION_NAME = (
        "useTwoFactorLoginRememberBrowserMutation"
    )
    REFERENCE_PAGE_URL = "https://www.facebook.com/ajax/bootloader-endpoint/?modules=TwoStepVerificationTwoFactorRememberBrowserRoot.react"

    VARIABLES = {}

    def send(self):

        variables = dict(self.VARIABLES)
        return super().send(variables)