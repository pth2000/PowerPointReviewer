"""在请求所属线程内接收 HTTP 数据，支持等待期间取消、代理/证书配置与输出空闲超时。"""

from __future__ import annotations

import asyncio
import os
import ssl
import time
from collections.abc import Callable
from contextlib import suppress
from dataclasses import dataclass
from pathlib import Path


@dataclass
class HTTPResponse:
    status_code: int
    text: str


class StreamError(ValueError):
    """表示模型回复未完整生成或服务返回了明确错误。"""


class NetworkError(RuntimeError):
    def __init__(self, message: str, response: HTTPResponse | None = None):
        super().__init__(message)
        self.response = response


def _transport_options(url: str) -> tuple[str | None, bool | ssl.SSLContext]:
    """读取系统代理与自定义 CA 证书环境变量。"""
    from requests.utils import get_environ_proxies, select_proxy

    proxy = select_proxy(url, get_environ_proxies(url))
    if proxy and '://' not in proxy:
        proxy = 'http://' + proxy
    verify: bool | ssl.SSLContext = True
    bundle = os.environ.get('REQUESTS_CA_BUNDLE') or os.environ.get('CURL_CA_BUNDLE')
    if bundle:
        if Path(bundle).is_dir():
            verify = ssl.create_default_context(capath=bundle)
        else:
            verify = ssl.create_default_context(cafile=bundle)
    return proxy, verify


def _run_cancellable(
    coro_factory,
    *,
    cancelled: Callable[[], bool],
    cancel_message: str,
    on_poll: Callable[[], None] | None = None,
):
    """在独立事件循环中执行异步请求，支持周期轮询取消与额外超时检查。"""

    async def run():
        request = asyncio.create_task(coro_factory())
        try:
            while not request.done():
                if cancelled():
                    raise InterruptedError(cancel_message)
                if on_poll is not None:
                    on_poll()
                await asyncio.wait({request}, timeout=0.1)
            if cancelled():
                raise InterruptedError(cancel_message)
            return request.result()
        finally:
            if not request.done():
                request.cancel()
                with suppress(asyncio.CancelledError):
                    await request
            elif not request.cancelled():
                request.exception()

    return asyncio.run(run())


def post_stream(
    url: str,
    *,
    headers: dict[str, str],
    payload: dict,
    timeout: int,
    on_chunk: Callable[[bytes], bool],
    cancelled: Callable[[], bool],
    on_connected: Callable[[], None] | None = None,
) -> HTTPResponse:
    """同步入口供工作线程调用，取消时等待异步连接关闭后再返回。"""
    import httpx

    if cancelled():
        raise InterruptedError('AI 处理已停止')
    proxy, verify = _transport_options(url)
    idle_timeout = max(int(timeout), 10)
    body = bytearray()
    status = 0
    last_output = time.monotonic()

    def diagnostic() -> HTTPResponse | None:
        return HTTPResponse(status, body.decode('utf-8-sig', errors='replace')) if status or body else None

    async def receive() -> HTTPResponse:
        nonlocal status, last_output
        limits = httpx.Timeout(idle_timeout, connect=min(idle_timeout, 10))
        try:
            async with httpx.AsyncClient(
                proxy=proxy,
                verify=verify,
                trust_env=False,
                timeout=limits,
                follow_redirects=False,
            ) as client:
                async with client.stream('POST', url, headers=headers, json=payload) as response:
                    status = response.status_code
                    if on_connected is not None:
                        on_connected()
                    async for content in response.aiter_bytes():
                        body.extend(content)
                        if status == 200 and on_chunk(content):
                            last_output = time.monotonic()
            return diagnostic() or HTTPResponse(status, '')
        except httpx.TimeoutException as exc:
            raise NetworkError('等待 AI 服务回复超时，请稍后重试或增加请求超时。', diagnostic()) from exc
        except httpx.HTTPError as exc:
            raise NetworkError('AI 服务连接中断，请检查网络后重试。\n\n原始错误：' + str(exc), diagnostic()) from exc
        except (ValueError, TypeError, KeyError, IndexError) as exc:
            message = str(exc) if isinstance(exc, StreamError) else '未能读取 AI 服务的回复，请查看错误详情。'
            raise NetworkError(message, diagnostic()) from exc

    def check_idle() -> None:
        if time.monotonic() - last_output >= idle_timeout:
            raise NetworkError('等待 AI 服务回复超时，请稍后重试或增加请求超时。', diagnostic())

    return _run_cancellable(
        receive,
        cancelled=cancelled,
        cancel_message='AI 处理已停止',
        on_poll=check_idle,
    )


def get_json(
    url: str,
    *,
    headers: dict[str, str],
    timeout: int,
    cancelled: Callable[[], bool],
) -> HTTPResponse:
    """发起可取消的 GET 请求读取接口响应文本。"""
    import httpx

    if cancelled():
        raise InterruptedError('已取消获取模型列表')
    proxy, verify = _transport_options(url)
    read_timeout = min(max(int(timeout or 15), 5), 30)

    async def fetch() -> HTTPResponse:
        limits = httpx.Timeout(read_timeout, connect=min(read_timeout, 8))
        try:
            async with httpx.AsyncClient(
                proxy=proxy,
                verify=verify,
                trust_env=False,
                timeout=limits,
                follow_redirects=False,
            ) as client:
                resp = await client.get(url, headers=headers)
                return HTTPResponse(resp.status_code, resp.text)
        except httpx.TimeoutException as exc:
            raise NetworkError('获取模型列表超时，请检查网络连接或手动填写模型名称。') from exc
        except httpx.HTTPError as exc:
            raise NetworkError(
                f'无法获取模型列表，请检查服务地址和网络连接。\n\n原始错误：{exc}'
            ) from exc

    return _run_cancellable(
        fetch,
        cancelled=cancelled,
        cancel_message='已取消获取模型列表',
    )
