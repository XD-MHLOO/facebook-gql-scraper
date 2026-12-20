import logging

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)

import unittest
import os

from dotenv import load_dotenv
import pyotp

import facebook_gql_scraper as fgs

load_dotenv()

# ============================================================
# Test constants
# ============================================================

PROFILE_ID = "100044296486382"
PROFILE_USERNAME = "Cristiano"
# FRIENDS_PROFILE_ID = "123"
POST_ID = "2397851114308533"
MEDIA_POST_ID = "1109890145162796"
COMMENT_ID = "2398004820959829"
GROUP_ID = "2781022932139267"
PAGE_ID = "51752540096"
AD_ID = "2388927751645629"

MAX_POSTS = 10
MAX_PHOTOS = 10
MAX_VIDEOS = 10
MAX_FOLLOWEES = 50
MAX_FOLLOWERS = 50
MAX_FRIENDS_FOLLOWEES = 50
MAX_FRIENDS_FOLLOWERS = 50
MAX_COMMENTS = 50
MAX_REACTORS = 50
MAX_GROUP_MEMBERS = 50
MAX_GROUP_POSTS = 10
MAX_SEARCH_RESULTS = 10
MAX_MARKETPLACE_RESULTS = 10

COOKIE_FILE="test_facebook_cookies.json"

# ============================================================
# Authentication callbacks
# ============================================================

def my_on_captcha(props: fgs.CaptchaProps) -> str:
    from twocaptcha import TwoCaptcha
    from twocaptcha.exceptions.api import ApiException

    solver = TwoCaptcha(os.environ["TWOCAPTCHA_API_KEY"])

    try:
        if props.captcha_type == "ARKOSE_CAPTCHA":
            return solver.funcaptcha(
                sitekey=props.pk,
                url=props.iframe_url,
                surl=props.surl,
                userAgent=props.user_agent,
            )["code"]

        if props.captcha_type == "GOOGLE_RECAPTCHA":
            return solver.recaptcha(
                version="v2",
                sitekey=props.sitekey,
                url=props.iframe_url,
                enterprise=1,
                action=props.action,
                invisible=0,
                userAgent=props.user_agent,
            )["code"]

        if props.captcha_type == "TEXT_CAPTCHA":
            import io
            import numpy as np
            from pydub import AudioSegment
            from moonshine_voice import Transcriber, get_model_for_language
            import re

            DIGITS = {
                "zero": "0", "oh": "0", "one": "1", "two": "2", "three": "3", "four": "4",
                "five": "5", "six": "6", "seven": "7", "eight": "8", "nine": "9",
            }

            # Decode MP3 as mono float32 in [-1, 1]
            audio = AudioSegment.from_file(io.BytesIO(props.mp3_bytes), format="mp3").set_channels(1)
            samples = np.asarray(audio.get_array_of_samples(), dtype=np.float32)
            samples /= 1 << (8 * audio.sample_width - 1)

            # Load Moonshine model
            model_path, model_arch = get_model_for_language("en")
            transcriber = Transcriber(model_path=model_path, model_arch=model_arch)

            # Transcribe
            result = transcriber.transcribe_without_streaming(samples, audio.frame_rate)
            text = " ".join(line.text.strip() for line in result.lines if line.text and line.text.strip())
            logging.info("Recognized text: %s", text)

            # Convert number words to digits
            tokens = re.findall(r"\d|[a-z]+", text.lower())
            number = "".join(DIGITS.get(t, t if t.isdigit() else "") for t in tokens)
            logging.info("Number: %s", number)

            return number
        
    except ApiException as e:
        logging.error("Failed to solve CAPTCHA: %s", e)
        return ""

    return ""


def my_on_2fa() -> tuple[str, str]:
    return "TOTP", pyotp.TOTP(os.environ["2FA_SETUP_KEY"]).now()

class TestFacebook(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        cls.fbContext = fgs.FacebookContext(
            login=True,
            credentials=(os.environ["FB_EMAIL"], os.environ["FB_PASSWORD"]),
            cookies_file=COOKIE_FILE, # empty cookie file on purpose to trigger login
            on_captcha=my_on_captcha,
            on_2fa=my_on_2fa,
            debug=True
        )

        # Trigger a request.
        _ = fgs.Post.from_post_id(cls.fbContext, post_id=POST_ID)

        assert cls.fbContext._login_state == fgs.LoginState.AUTHENTICATED

    # ========================================================
    # Profile
    # ========================================================

    def test_profile_from_user_id(self):
        user = fgs.Profile.from_user_id(self.fbContext, user_id=PROFILE_ID)
        self.assertIsNotNone(user)
        self.assertEqual(user.id, PROFILE_ID)

    def test_profile_from_username(self):
        user = fgs.Profile.from_username(self.fbContext, username=PROFILE_USERNAME)
        self.assertIsNotNone(user)
        self.assertEqual(user.username, PROFILE_USERNAME)

    def test_profile_from_page_id(self):
        user = fgs.Profile.from_page_id(self.fbContext, page_id=PAGE_ID)
        self.assertIsNotNone(user)
        self.assertEqual(user.page_id, PAGE_ID)

    def test_profile_posts(self):
        user = fgs.Profile.from_user_id(self.fbContext, user_id=PROFILE_ID)

        posts = []
        for i, post in enumerate(user.get_posts()):
            posts.append(post)
            if i >= MAX_POSTS - 1:
                break

        self.assertTrue(len(posts) > 0)

    def test_profile_photo_posts(self):
        user = fgs.Profile.from_user_id(self.fbContext, user_id=PROFILE_ID)

        photo_posts = []
        for i, mp in enumerate(user.get_photo_posts()):
            photo_posts.append(mp)
            if i >= MAX_PHOTOS - 1:
                break

        self.assertTrue(len(photo_posts) > 0)

        for mp in photo_posts:
            self.assertIsInstance(mp, fgs.MediaPost)
            self.assertIsInstance(mp.media, fgs.Photo)


    def test_profile_video_posts(self):
        user = fgs.Profile.from_user_id(self.fbContext, user_id=PROFILE_ID)

        video_posts = []
        for i, mp in enumerate(user.get_video_posts()):
            video_posts.append(mp)
            if i >= MAX_VIDEOS - 1:
                break

        self.assertTrue(len(video_posts) > 0)

        for mp in video_posts:
            self.assertIsInstance(mp, fgs.MediaPost)
            self.assertIsInstance(mp.media, fgs.Video)

    def test_profile_followees(self):
        user = fgs.Profile.from_user_id(self.fbContext, user_id=PROFILE_ID)

        followees = []
        for i, followee in enumerate(user.get_followees()):
            followees.append(followee)
            if i >= MAX_FOLLOWEES - 1:
                break

        self.assertTrue(len(followees) > 0)

    def test_profile_followers(self):
        user = fgs.Profile.from_user_id(self.fbContext, user_id=PROFILE_ID)

        followers = []
        for i, follower in enumerate(user.get_followers()):
            followers.append(follower)
            if i >= MAX_FOLLOWERS - 1:
                break

        self.assertTrue(len(followers) > 0)

    # def test_friends_followees(self):
    #     user = fgs.Profile.from_user_id(self.fbContext, user_id=FRIENDS_PROFILE_ID)

    #     followees = []
    #     for i, followee in enumerate(user.get_friends_followees()):
    #         followees.append(followee)
    #         if i >= MAX_FRIENDS_FOLLOWEES - 1:
    #             break

    #     self.assertTrue(len(followees) > 0)

    # def test_friends_followers(self):
    #     user = fgs.Profile.from_user_id(self.fbContext, user_id=FRIENDS_PROFILE_ID)

    #     followers = []
    #     for i, follower in enumerate(user.get_friends_followers()):
    #         followers.append(follower)
    #         if i >= MAX_FRIENDS_FOLLOWERS - 1:
    #             break

    #     self.assertTrue(len(followers) > 0)

    # ========================================================
    # Post
    # ========================================================

    def test_post(self):
        post = fgs.Post.from_post_id(self.fbContext, post_id=POST_ID)
        self.assertIsNotNone(post)
        self.assertEqual(post.id, POST_ID)

    def test_post_comments(self):
        post = fgs.Post.from_post_id(self.fbContext, post_id=POST_ID)

        comments = []
        for i, comment in enumerate(post.get_comments()):
            comments.append(comment)
            if i >= MAX_COMMENTS - 1:
                break

        self.assertTrue(len(comments) > 0)

    def test_post_reactors(self):
        post = fgs.Post.from_post_id(self.fbContext, post_id=POST_ID)

        reactors = []
        for i, reactor in enumerate(post.get_reactors()):
            reactors.append(reactor)
            if i >= MAX_REACTORS - 1:
                break

        self.assertTrue(len(reactors) > 0)

    # ========================================================
    # MediaPost
    # ========================================================



    def test_media_post(self):

        mp = fgs.MediaPost.from_media_post_id(self.fbContext, media_post_id=MEDIA_POST_ID)

        self.assertIsNotNone(mp)
        self.assertEqual(mp.id, MEDIA_POST_ID)
        self.assertIsNotNone(mp.media)
        self.assertIn(
            type(mp.media).__name__,
            {"Photo", "Video"},
        )


    def test_media_post_comments(self):
        """MediaPost.get_comments() yields Comment objects."""
        mp = fgs.MediaPost.from_media_post_id(self.fbContext, media_post_id=MEDIA_POST_ID)

        comments = []
        for i, c in enumerate(mp.get_comments()):
            comments.append(c)
            if i >= MAX_COMMENTS - 1:
                break

        # Media posts may legitimately have 0 comments; only assert types
        for c in comments:
            self.assertIsInstance(c, fgs.Comment)
            self.assertIsNotNone(c.id)


    def test_media_post_reactors(self):
        mp = fgs.MediaPost.from_media_post_id(self.fbContext, media_post_id=MEDIA_POST_ID)

        reactors = []
        for i, r in enumerate(mp.get_reactors()):
            reactors.append(r)
            if i >= MAX_REACTORS - 1:
                break

        for r in reactors:
            self.assertIsInstance(r, fgs.Reactor)


    def test_media_post_parent_post(self):
        mp = fgs.MediaPost.from_media_post_id(self.fbContext, media_post_id=MEDIA_POST_ID)

        # Parent post may or may not be exposed depending on the payload
        if mp.post is None:
            self.skipTest("MediaPost has no parent post exposed.")

        self.assertIsInstance(mp.post, fgs.Post)
        self.assertIsNotNone(mp.post.id)


    def test_post_media_posts(self):
        post = fgs.Post.from_post_id(self.fbContext, post_id=POST_ID)

        media_posts = list(post.get_media_posts())

        if not media_posts:
            self.skipTest("Post has no media posts.")

        for mp in media_posts:
            self.assertIsInstance(mp, fgs.MediaPost)
            self.assertIsNotNone(mp.id)
            self.assertIsNotNone(mp.media)
            self.assertIn(
                type(mp.media).__name__,
                {"Photo", "Video"},
            )

    # ========================================================
    # Comment
    # ========================================================

    def test_comment_reactors_and_replies(self):
        post = fgs.Post.from_post_id(self.fbContext, post_id=POST_ID)

        found_comment = False
        reactors = []
        replies = []
        subreplies = []

        for comment in post.get_comments():
            if comment.id == COMMENT_ID:
                found_comment = True

                for i, reactor in enumerate(comment.get_reactors()):
                    reactors.append(reactor)
                    if i >= MAX_REACTORS - 1:
                        break

                # for comment_reply in comment.get_replies():
                #     replies.append(comment_reply)
                #     for comment_subreply in comment_reply.get_replies():
                #         subreplies.append(comment_subreply)
                break

        self.assertTrue(found_comment)
        self.assertIsNotNone(reactors)
        # self.assertIsNotNone(replies)
        # self.assertIsNotNone(subreplies)

    # ========================================================
    # Group
    # ========================================================

    def test_group(self):
        group = fgs.Group.from_group_id(self.fbContext, group_id=GROUP_ID)
        self.assertIsNotNone(group)
        self.assertEqual(group.id, GROUP_ID)

    def test_group_members(self):
        group = fgs.Group.from_group_id(self.fbContext, group_id=GROUP_ID)

        members = []
        for i, member in enumerate(group.get_members()):
            members.append(member)
            if i >= MAX_GROUP_MEMBERS - 1:
                break

        self.assertTrue(len(members) > 0)

    def test_group_posts(self):
        group = fgs.Group.from_group_id(self.fbContext, group_id=GROUP_ID)

        posts = []
        for i, post in enumerate(group.get_posts()):
            posts.append(post)
            if i >= MAX_GROUP_POSTS - 1:
                break

        self.assertTrue(len(posts) > 0)

    # ========================================================
    # Search
    # ========================================================

    def test_search_filter_types(self):
        engine = fgs.SearchEngine(self.fbContext)

        SEARCH_FILTER_TYPES = {
            "profile": (fgs.Profile,),
            "page": (fgs.Profile,),
            "post": (fgs.PostBase,),
            "group": (fgs.Group,),
            "all": (fgs.Profile, fgs.PostBase, fgs.Group),
        }

        for filter_type, expected_types in SEARCH_FILTER_TYPES.items():
            with self.subTest(filter_type=filter_type):
                results = []
                for i, item in enumerate(
                    engine.general.search("facebook", filter_type=filter_type)
                ):
                    results.append(item)
                    if i >= MAX_SEARCH_RESULTS - 1:
                        break

                if not results:
                    self.skipTest(f"{filter_type} search returned no results.")

                for item in results:
                    self.assertIsInstance(item, expected_types)
                    self.assertIsNotNone(item.id)


    # ========================================================
    # Marketplace
    # ========================================================

    def test_search_marketplace(self):
        engine = fgs.SearchEngine(self.fbContext)

        results = []
        for i, listing in enumerate(
            engine.marketplace.search("iphone", is_stock_available=True)
        ):
            results.append(listing)
            if i >= MAX_MARKETPLACE_RESULTS - 1:
                break

        if not results:
            self.skipTest("Marketplace search returned no results.")

        for listing in results:
            self.assertIsInstance(listing, fgs.MarketplaceListing)
            self.assertIsNotNone(listing.id)

    def test_marketplace_listing(self):
        """Discover a live listing via search, then load it via from_listing_id()."""
        engine = fgs.SearchEngine(self.fbContext)

        listing_id = None
        for listing in engine.marketplace.search("iphone", is_stock_available=True):
            if listing.id:
                listing_id = listing.id
                break

        if listing_id is None:
            self.skipTest("No live Marketplace listing available.")

        listing = fgs.MarketplaceListing.from_listing_id(
            self.fbContext, listing_id=listing_id
        )

        self.assertIsNotNone(listing)
        self.assertEqual(listing.id, listing_id)

    # ========================================================
    # Advertisement
    # ========================================================

    def test_advertisement(self):
        ad = fgs.Advertisement.from_ad_id(
            self.fbContext,
            ad_id=AD_ID,
        )

        self.assertIsInstance(ad, fgs.Advertisement)
        self.assertEqual(ad.id, AD_ID)
        self.assertIsNotNone(ad.snapshot)


    def test_advertisement_collation(self):
        ad = fgs.Advertisement.from_ad_id(
            self.fbContext,
            ad_id=AD_ID,
        )

        related_ads = []
        for i, related_ad in enumerate(ad.get_collation()):
            related_ads.append(related_ad)
            if i >= MAX_SEARCH_RESULTS - 1:
                break

        for related_ad in related_ads:
            self.assertIsInstance(related_ad, fgs.Advertisement)
            self.assertIsNotNone(related_ad.id)

    def test_search_advertisements(self):
        engine = fgs.SearchEngine(self.fbContext)

        results = []
        for i, ad in enumerate(
            engine.ad_library.search(
                query="Nike",
                filter_page_id="0",
                filter_active_status="ALL",
                filter_country="US",
            )
        ):
            results.append(ad)
            if i >= MAX_SEARCH_RESULTS - 1:
                break

        self.assertGreater(len(results), 0)

if __name__ == "__main__":
    unittest.main()