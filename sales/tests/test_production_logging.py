"""T-398 O1：正式站（DEBUG=0）發生 500 時，traceback 要留在容器 log。"""

import io
import logging
import sys
from contextlib import contextmanager
from unittest import mock

from django.conf import settings
from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from django.urls import path, reverse
from django.utils.log import configure_logging

import config.urls


class _ExplodingViewError(RuntimeError):
    pass


def _explode(request):
    raise _ExplodingViewError("t398-boom-marker")


urlpatterns = [path("__t398_boom__/", _explode), *config.urls.urlpatterns]
handler500 = config.urls.handler500


@contextmanager
def _production_logging():
    """以 DEBUG=0 重新套用 settings.LOGGING，console 輸出導到記憶體；結束後還原測試環境的設定。"""
    captured = io.StringIO()
    try:
        with override_settings(DEBUG=False), mock.patch.object(sys, "stderr", captured):
            configure_logging(settings.LOGGING_CONFIG, settings.LOGGING)
            yield captured
    finally:
        configure_logging(settings.LOGGING_CONFIG, settings.LOGGING)


@override_settings(ROOT_URLCONF=__name__)
class ProductionLoggingTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_superuser("t398-admin", password="unused-pass-398")
        self.client.raise_request_exception = False
        self.client.force_login(self.user)

    def test_unhandled_exception_leaves_traceback_in_console_log(self):
        with _production_logging() as log:
            response = self.client.get("/__t398_boom__/")

        self.assertEqual(response.status_code, 500)
        output = log.getvalue()
        self.assertIn("Traceback (most recent call last)", output)
        self.assertIn("_ExplodingViewError: t398-boom-marker", output)
        self.assertIn("django.request", output)
        self.assertIn("request_failed", output)

    def test_not_found_is_not_logged_as_error(self):
        with _production_logging() as log:
            self.client.get("/__t398_missing__/")

        self.assertNotIn("Not Found", log.getvalue())

    def test_invalid_filter_date_is_a_quiet_400(self):
        with _production_logging() as log:
            response = self.client.get(reverse("order_list"), {"date_from": "not-a-date"})

        self.assertEqual(response.status_code, 400)
        self.assertNotIn("Traceback", log.getvalue())

    def test_other_security_events_are_still_logged(self):
        with _production_logging() as log:
            logging.getLogger("django.security.DisallowedHost").error("t398-host-marker")

        self.assertIn("ERROR django.security.DisallowedHost t398-host-marker", log.getvalue())

    def test_application_info_messages_reach_console(self):
        with _production_logging() as log:
            logging.getLogger("sales.t398").info("t398-info-marker")

        self.assertIn("INFO sales.t398 t398-info-marker", log.getvalue())
