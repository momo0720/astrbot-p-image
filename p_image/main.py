import asyncio
import base64
import io
import random
import time
from pathlib import Path

import aiohttp
from PIL import Image as PILImage

from astrbot.api import logger
from astrbot.api.event import AstrMessageEvent, filter
from astrbot.api.star import Context, Star
from astrbot.core.utils.astrbot_path import get_astrbot_temp_path


class PImagePlugin(Star):
    """P Image text-to-image plugin."""

    def __init__(self, context: Context, config=None) -> None:
        super().__init__(context)
        self.config = config or {}
        self._models_cache: list[str] = []
        self._models_cache_expires_at = 0.0
        self._key_state_path = Path(get_astrbot_temp_path()) / "tianbo_image_key_state.txt"

    def _cfg(self, key: str, default=None):
        return self.config.get(key, default)

    def _get_api_keys(self) -> list[str]:
        api_keys = self._cfg("api_keys", []) or []
        if isinstance(api_keys, str):
            api_keys = [line.strip() for line in api_keys.splitlines() if line.strip()]
        if not api_keys and self._cfg("api_key"):
            api_keys = [str(self._cfg("api_key")).strip()]
        return [str(key).strip() for key in api_keys if str(key).strip()]

    def _check_cfg(self) -> str | None:
        if not self._cfg("api_base_url"):
            return "❌ 插件未配置 API 地址。"
        if not self._get_api_keys():
            return "❌ 插件未配置 API Key。"
        if not self._cfg("text_model"):
            return "❌ 插件未配置文生图模型名称。"
        return None

    def _get_default_model(self) -> str:
        return str(self._cfg("text_model", "your-default-model")).strip() or "your-default-model"

    def _get_models_cache_ttl(self) -> int:
        return int(self._cfg("models_cache_ttl", 300))

    def _get_key_strategy(self) -> str:
        strategy = str(self._cfg("key_strategy", "random")).strip().lower()
        return strategy if strategy in {"random", "round_robin"} else "random"

    def _get_ordered_api_keys(self) -> list[tuple[int, str]]:
        api_keys = self._get_api_keys()
        indexed_keys = list(enumerate(api_keys, start=1))
        if len(indexed_keys) <= 1:
            return indexed_keys

        strategy = self._get_key_strategy()
        if strategy == "round_robin":
            start_index = 0
            if self._key_state_path.exists():
                try:
                    start_index = int(self._key_state_path.read_text().strip())
                except Exception:
                    start_index = 0
            start_index = start_index % len(indexed_keys)
            ordered = indexed_keys[start_index:] + indexed_keys[:start_index]
            next_index = (start_index + 1) % len(indexed_keys)
            self._key_state_path.write_text(str(next_index), encoding="utf-8")
            return ordered

        random.shuffle(indexed_keys)
        return indexed_keys

    def _parse_prompt_and_model(self, prompt: str, models: list[str]) -> tuple[str, str]:
        prompt = prompt.strip()
        parts = prompt.split(maxsplit=1)
        if parts and parts[0].isdigit():
            index = int(parts[0]) - 1
            if 0 <= index < len(models):
                prompt = parts[1].strip() if len(parts) > 1 else ""
                return models[index], prompt
        return self._get_default_model(), prompt

    async def _download_image(
        self, session: aiohttp.ClientSession, url: str
    ) -> tuple[bytes | None, str | None]:
        last_error = None
        retries = int(self._cfg("download_retries", 2))
        for attempt in range(retries + 1):
            try:
                async with session.get(url) as img_resp:
                    if img_resp.status != 200:
                        last_error = f"图片下载失败：HTTP {img_resp.status}"
                    else:
                        return await img_resp.read(), None
            except Exception as e:
                last_error = str(e)
                logger.warning(
                    f"P Image 图片下载异常，第 {attempt + 1}/{retries + 1} 次: {e}"
                )
            if attempt < retries:
                await asyncio.sleep(1)
        return None, last_error or "图片下载失败"

    def _save_image_to_temp_file(self, image_bytes: bytes, model: str) -> str:
        temp_dir = get_astrbot_temp_path()
        file_path = (
            f"{temp_dir}/tianbo_{model}_{int(time.time() * 1000)}_"
            f"{random.randint(1000, 9999)}.jpg"
        )
        image = PILImage.open(io.BytesIO(image_bytes)).convert("RGB")
        image.save(file_path, format="JPEG", quality=95)
        return file_path

    async def _fetch_models(
        self, force_refresh: bool = False
    ) -> tuple[list[str], str | None]:
        now = time.time()
        if (
            not force_refresh
            and self._models_cache
            and now < self._models_cache_expires_at
        ):
            return list(self._models_cache), None

        base_url = self._cfg(
            "api_base_url", "https://example.com/v1"
        ).rstrip("/")
        timeout = aiohttp.ClientTimeout(total=int(self._cfg("timeout", 180)))
        api_keys = self._get_api_keys()
        if not api_keys:
            return [], "❌ 插件未配置 API Key。"

        last_error = None
        for key_index, api_key in enumerate(api_keys, start=1):
            try:
                async with aiohttp.ClientSession(timeout=timeout) as session:
                    async with session.get(
                        f"{base_url}/models",
                        headers={"Authorization": f"Bearer {api_key}"},
                    ) as resp:
                        data = await resp.json()
                    if resp.status != 200:
                        last_error = (
                            data.get("error", {}).get("message")
                            or data.get("message")
                            or f"HTTP {resp.status}"
                        )
                        logger.warning(
                            f"P Image 获取模型列表失败，key {key_index}/{len(api_keys)}: {last_error}"
                        )
                        continue
                    models = [
                        str(item.get("id")).strip()
                        for item in (data.get("data") or [])
                        if isinstance(item, dict) and str(item.get("id", "")).strip()
                    ]
                    self._models_cache = list(models)
                    self._models_cache_expires_at = (
                        time.time() + self._get_models_cache_ttl()
                    )
                    return models, None
            except Exception as e:
                last_error = str(e)
                logger.warning(
                    f"P Image 获取模型列表异常，key {key_index}/{len(api_keys)}: {e}"
                )
        return [], last_error or "获取模型列表失败"

    async def _request_image_api(
        self, *, prompt: str, model: str
    ) -> tuple[bytes | None, str | None, int | None]:
        base_url = self._cfg(
            "api_base_url", "https://example.com/v1"
        ).rstrip("/")
        timeout = aiohttp.ClientTimeout(total=int(self._cfg("timeout", 180)))
        retries = int(self._cfg("request_retries", 2))
        ordered_api_keys = self._get_ordered_api_keys()
        last_error = None

        for key_tag, api_key in ordered_api_keys:
            for attempt in range(retries + 1):
                try:
                    logger.info(
                        f"P Image 请求开始，model={model}，key #{key_tag}/{len(ordered_api_keys)}，尝试 {attempt + 1}/{retries + 1}"
                    )
                    async with aiohttp.ClientSession(timeout=timeout) as session:
                        headers = {
                            "Authorization": f"Bearer {api_key}",
                            "Content-Type": "application/json",
                        }
                        payload = {
                            "model": model,
                            "prompt": prompt,
                            "size": self._cfg("size", "1024x1024"),
                        }
                        async with session.post(
                            f"{base_url}/images/generations",
                            headers=headers,
                            json=payload,
                        ) as resp:
                            try:
                                data = await resp.json()
                            except Exception:
                                text = await resp.text()
                                last_error = (
                                    f"接口返回非 JSON：HTTP {resp.status} {text[:300]}"
                                )
                                logger.warning(f"P Image 非 JSON 响应: {last_error}")
                                if attempt < retries:
                                    await asyncio.sleep(1)
                                    continue
                                break

                        if resp.status != 200:
                            last_error = (
                                data.get("error", {}).get("message")
                                or data.get("message")
                                or f"HTTP {resp.status}"
                            )
                            logger.warning(
                                f"P Image 文生图失败，model={model}，key #{key_tag}/{len(ordered_api_keys)}，HTTP {resp.status}: {last_error}"
                            )
                            if attempt < retries:
                                await asyncio.sleep(1)
                                continue
                            break

                        items = data.get("data") or []
                        if not items:
                            last_error = "接口未返回图片数据"
                            if attempt < retries:
                                await asyncio.sleep(1)
                                continue
                            break

                        item = items[0]
                        if item.get("b64_json"):
                            return (
                                base64.b64decode(item["b64_json"]),
                                None,
                                key_tag,
                            )
                        if item.get("url"):
                            image_bytes_result, error = await self._download_image(
                                session, item["url"]
                            )
                            if image_bytes_result:
                                return image_bytes_result, None, key_tag
                            last_error = error
                            if attempt < retries:
                                await asyncio.sleep(1)
                                continue
                            break

                        last_error = "未找到可用图片字段（b64_json/url）"
                        if attempt < retries:
                            await asyncio.sleep(1)
                            continue
                        break
                except Exception as e:
                    last_error = str(e)
                    logger.warning(
                        f"P Image 请求异常，model={model}，key #{key_tag}/{len(ordered_api_keys)}，尝试 {attempt + 1}/{retries + 1}: {e}"
                    )
                    if attempt < retries:
                        await asyncio.sleep(1)
                        continue
            logger.warning(f"P Image 切换下一个 key，当前错误: {last_error}")
        return None, last_error or "画图请求失败", None

    @filter.command("p画图帮助")
    async def draw_help(self, event: AstrMessageEvent):
        yield event.plain_result(
            "🎨 P Image 画图插件\n"
            "命令：/p画图 <提示词>\n"
            "命令：/p画图 1 <提示词>\n"
            "命令：/p画图模型列表\n"
            f"默认模型：{self._get_default_model()}\n"
            f"模型列表缓存：{self._get_models_cache_ttl()} 秒\n"
            f"Key 策略：{self._get_key_strategy()}\n"
            "特性：支持多个 API Key、失败自动重试并切换 Key"
        )

    @filter.command("p画图模型列表")
    async def draw_model_list(self, event: AstrMessageEvent):
        err = self._check_cfg()
        if err:
            yield event.plain_result(err)
            return

        yield event.plain_result("🔎 正在获取模型列表，请稍候…")
        models, error = await self._fetch_models()
        if error:
            yield event.plain_result(f"❌ 获取模型列表失败：{error}")
            return
        if not models:
            yield event.plain_result("❌ 模型列表为空")
            return

        lines = ["🧾 可用画图模型列表："]
        for index, model in enumerate(models, start=1):
            suffix = "（默认）" if model == self._get_default_model() else ""
            lines.append(f"{index}. {model}{suffix}")
        yield event.plain_result("\n".join(lines))

    @filter.command("p画图")
    async def draw_image(self, event: AstrMessageEvent):
        err = self._check_cfg()
        if err:
            yield event.plain_result(err)
            return

        prompt = event.message_str.strip()
        if prompt.startswith("/p画图"):
            prompt = prompt[len("/p画图") :].strip()
        elif prompt.startswith("p画图"):
            prompt = prompt[len("p画图") :].strip()

        models, model_error = await self._fetch_models()
        if model_error:
            yield event.plain_result(f"❌ 获取模型列表失败：{model_error}")
            return

        model, prompt = self._parse_prompt_and_model(prompt, models)
        if not prompt:
            yield event.plain_result("用法：/p画图 <提示词> 或 /p画图 1 <提示词>")
            return

        try:
            yield event.plain_result("🎨 正在进行[文生图]，请稍候…")
            image_bytes, error, key_index = await self._request_image_api(
                prompt=prompt, model=model
            )
            if error:
                yield event.plain_result(f"❌ 画图失败：{error}")
                return
            key_tag = f"#key{key_index}" if key_index else "#key?"
            image_path = self._save_image_to_temp_file(image_bytes, model)
            yield (
                event.make_result()
                .message(
                    f"🖼️ 模式：文生图\n模型：{model}\n使用：{key_tag}\n提示词：{prompt}"
                )
                .file_image(image_path)
            )
        except Exception as e:
            logger.error(f"P Image 画图异常: {e}")
            yield event.plain_result(f"❌ 画图失败：{e}")
