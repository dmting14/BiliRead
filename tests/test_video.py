import unittest

from video import echo_video_url


class VideoTests(unittest.TestCase):
    def test_example(self):
        self.assertEqual(echo_video_url("https://www.bilibili.com/video/BV12Wkqz6Eto"),
                         "已收到视频链接，BV号：BV12Wkqz6Eto")

    def test_share_parameters(self):
        self.assertEqual(echo_video_url("https://bilibili.com/video/BV1234567890/?p=2#t=5"),
                         "已收到视频链接，BV号：BV1234567890")

    def test_invalid_links(self):
        for url in ("https://www.bilibili.com.example/video/BV12Wkqz6Eto",
                    "https://www.bilibili.com/video/short", "BV12Wkqz6Eto"):
            with self.subTest(url=url), self.assertRaises(ValueError):
                echo_video_url(url)
