"""Exercise the installed native aiohttp wheel without opening a socket."""

import asyncio
import unittest
from importlib.machinery import EXTENSION_SUFFIXES

import aiohttp
from aiohttp import _http_parser, _http_writer, http_parser, http_writer
from aiohttp._websocket import mask, reader_c
from aiohttp.base_protocol import BaseProtocol
from multidict import CIMultiDict


class AiohttpTest(unittest.IsolatedAsyncioTestCase):
    def test_native_modules(self):
        self.assertEqual(aiohttp.__version__, "3.13.1")
        for module in (_http_parser, _http_writer, mask, reader_c):
            with self.subTest(module=module.__name__):
                self.assertTrue(module.__file__.endswith(tuple(EXTENSION_SUFFIXES)), module.__file__)
        self.assertIs(http_parser.HttpRequestParser, _http_parser.HttpRequestParser)
        self.assertIs(http_parser.HttpResponseParser, _http_parser.HttpResponseParser)
        self.assertIs(http_writer._serialize_headers, _http_writer._serialize_headers)

    async def test_request_round_trip(self):
        loop = asyncio.get_running_loop()
        parser = _http_parser.HttpRequestParser(BaseProtocol(loop), loop, 65536)
        headers = CIMultiDict({"Host": "example.invalid", "Content-Length": "4"})
        data = _http_writer._serialize_headers("POST /echo?id=7 HTTP/1.1", headers)
        self.assertFalse(parser.feed_data(data[:10])[0])
        messages, upgraded, tail = parser.feed_data(data[10:] + b"ping")
        self.assertFalse(upgraded)
        self.assertEqual(tail, b"")
        (request, body), = messages
        self.assertEqual(request.method, "POST")
        self.assertEqual(request.url.path, "/echo")
        self.assertEqual(request.url.query["id"], "7")
        self.assertEqual(request.headers["host"], "example.invalid")
        self.assertTrue(body.is_eof())
        self.assertEqual(await body.read(), b"ping")

    async def test_chunked_response(self):
        loop = asyncio.get_running_loop()
        parser = _http_parser.HttpResponseParser(BaseProtocol(loop), loop, 65536)
        messages, _, _ = parser.feed_data(
            b"HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\n"
            b"2\r\npo\r\n2\r\nng\r\n0\r\n\r\n"
        )
        (response, body), = messages
        self.assertEqual(response.code, 200)
        self.assertTrue(response.chunked)
        self.assertTrue(body.is_eof())
        self.assertEqual(await body.read(), b"pong")


if __name__ == "__main__":
    unittest.main()
