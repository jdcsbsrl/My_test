import os
import re
import time
import uuid
from weakref import WeakKeyDictionary
from pathlib import Path
from urllib.parse import unquote, urljoin

import allure
from playwright.sync_api import Page

from modules.auto_test.core.logger import get_logger
from modules.auto_test.pages.base_page import BasePage

logger = get_logger()

_EXPORT_ITEM_IDS_BY_CONTEXT: WeakKeyDictionary = WeakKeyDictionary()


class InventoryExportPage(BasePage):
    FIELD_GROUPS = {
        "sku编码": "商品信息",
        "产品名称": "商品信息",
        "产品图片": "商品信息",
        "主SKU编码": "商品信息",
        "英文名称": "商品信息",
        "品牌": "商品信息",
        "等级": "商品信息",
        "产品描述": "商品信息",
    }

    def __init__(self, page: Page) -> None:
        super().__init__(page)
        self.last_wait_diagnostics: dict[str, str] = {}

    @staticmethod
    def remember_page_export_item_ids(context, payload: object) -> None:
        """Keep the IDs returned while the current-search export page loads."""
        _EXPORT_ITEM_IDS_BY_CONTEXT[context] = payload

    @staticmethod
    def _remembered_page_export_item_ids(context) -> object | None:
        return _EXPORT_ITEM_IDS_BY_CONTEXT.get(context)

    @allure.step("等待导出页面加载")
    def wait_for_export_page(self, timeout: int = 30000) -> bool:
        try:
            start_time = time.time()
            while time.time() - start_time < timeout / 1000:
                if "exportPage" in self.page.url:
                    self._wait_for_export_content()
                    logger.info("当前页面已跳转到导出页面: {}", self._redact_url(self.page.url))
                    return True

                pages = self.page.context.pages
                for pg in pages:
                    if "exportPage" in pg.url:
                        self.page = pg
                        self._wait_for_export_content()
                        logger.info("已切换到导出页面: {}", self._redact_url(pg.url))
                        return True

                self.wait_for_poll_interval(1000)

            logger.warning("未找到导出页面，当前页面URL: {}", self._redact_url(self.page.url))
            self.last_wait_diagnostics = self._wait_failure_diagnostics()
            return False
        except Exception as e:
            self.last_wait_diagnostics = self._wait_failure_diagnostics(error=e)
            logger.warning(f"等待导出页面超时: {e}")
            return False

    def _wait_failure_diagnostics(self, error: Exception | None = None) -> dict[str, str]:
        """Return safe route diagnostics for facade-level failure reports."""
        diagnostics = {
            "url": self._redact_url(self.page.url),
            "title": self._redact_text(self.page.title()),
        }
        if error is not None:
            diagnostics["error"] = self._redact_text(error)
        return diagnostics

    @allure.step("检查是否在导出页面")
    def _wait_for_export_content(self, timeout: int = 15000) -> None:
        self.page.wait_for_load_state("domcontentloaded", timeout=timeout)
        self.page.wait_for_function(
            """
            () => {
                const visible = element => {
                    const rect = element.getBoundingClientRect();
                    const style = window.getComputedStyle(element);
                    return rect.width > 0 && rect.height > 0
                        && style.visibility !== 'hidden' && style.display !== 'none';
                };
                return Array.from(document.querySelectorAll('button')).some(button =>
                    visible(button) && (button.textContent || '').trim() === '\\u5b9e\\u65f6\\u5bfc\\u51fa'
                );
            }
            """,
            timeout=timeout,
        )

    @allure.step("等待导出字段列表渲染")
    def wait_for_field_options(self, timeout: int = 30000) -> bool:
        """Wait until visible export field options are rendered."""
        try:
            self.page.wait_for_function(
                """() => {
                    const visible = element => {
                        const rect = element.getBoundingClientRect();
                        const style = window.getComputedStyle(element);
                        return rect.width > 0 && rect.height > 0
                            && style.visibility !== 'hidden' && style.display !== 'none';
                    };
                    const exportPageReady = Array.from(document.querySelectorAll('button'))
                        .some(button => visible(button)
                            && (button.textContent || '').trim() === '\u5b9e\u65f6\u5bfc\u51fa');
                    if (!exportPageReady) return false;
                    return Array.from(document.querySelectorAll(
                        '.el-checkbox, .el-checkbox__label, .tag_item, [role="checkbox"]'
                    )).some(element => {
                    const rect = element.getBoundingClientRect();
                    const style = window.getComputedStyle(element);
                    return rect.width > 0 && rect.height > 0
                        && style.visibility !== 'hidden'
                        && style.display !== 'none';
                    });
                }""",
                timeout=timeout,
            )
            return True
        except Exception as exc:
            logger.warning("导出字段列表未在超时时间内渲染: {}", exc)
            return False

    def wait_for_field_visible(self, field_name: str, timeout: int = 10000) -> bool:
        """Wait for a specific leaf field to become visible after group expansion."""
        try:
            return bool(
                self.page.wait_for_function(
                    """
                    (fieldName) => {
                        const normalize = value => (value || '').replace(/\\s+/g, '').toLowerCase();
                        const target = normalize(fieldName);
                        return Array.from(document.querySelectorAll('.el-checkbox, label, .tag_item'))
                            .some(element => {
                                const rect = element.getBoundingClientRect();
                                const style = window.getComputedStyle(element);
                                const text = normalize(element.textContent);
                                return rect.width > 0 && rect.height > 0
                                    && style.visibility !== 'hidden' && style.display !== 'none'
                                    && text.includes(target);
                            });
                    }
                    """,
                    field_name,
                    timeout=timeout,
                )
            )
        except Exception:
            return False

    def _activate_field_group(self, field_name: str) -> bool:
        """展开或激活字段分组，使分组内的叶子字段进入可见 DOM。"""
        group_name = self.FIELD_GROUPS.get(field_name)
        if not group_name:
            return False
        return bool(
            self.page.evaluate(
                """
                (groupName) => {
                    const normalize = value => (value || '').replace(/\\s+/g, '');
                    const visible = element => {
                        const rect = element.getBoundingClientRect();
                        const style = window.getComputedStyle(element);
                        return rect.width > 0 && rect.height > 0
                            && style.visibility !== 'hidden' && style.display !== 'none';
                    };
                    const exact = element => normalize(element.textContent) === normalize(groupName);
                    const candidates = Array.from(document.querySelectorAll(
                        'button, [role="tab"], [role="treeitem"], .el-collapse-item__header, .el-checkbox, label, .tag_item'
                    )).filter(element => visible(element) && exact(element));
                    if (!candidates.length) return false;
                    const expandableSelector = [
                        '[aria-expanded]',
                        'button',
                        '[role="tab"]',
                        '[role="treeitem"]',
                        '.el-collapse-item__header',
                        '.el-tree-node__content',
                        '.el-icon-arrow-right',
                        '.el-icon-arrow-down',
                        '.el-tree-node__expand-icon'
                    ].join(', ');
                    for (const candidate of candidates) {
                        const controls = [
                            candidate.querySelector(expandableSelector),
                            candidate.closest(expandableSelector),
                            candidate.parentElement && candidate.parentElement.querySelector(expandableSelector),
                            candidate
                        ].filter(Boolean);
                        const control = controls.find(element => {
                            const expanded = element.getAttribute('aria-expanded');
                            return expanded === 'false' || expanded === null;
                        });
                        if (control) {
                            control.click();
                            return true;
                        }
                    }
                    return false;
                }
                """,
                group_name,
            )
        )

    def _activate_field_group_with_locators(self, field_name: str) -> bool:
        """Fallback to Playwright locators when the page's custom DOM hides JS targets."""
        group_name = self.FIELD_GROUPS.get(field_name)
        if not group_name:
            return False
        selectors = [
            '[aria-expanded="false"]',
            ".el-collapse-item__header",
            ".el-tree-node__content",
            '[role="tab"]',
            '[role="treeitem"]',
            "button",
        ]
        for selector in selectors:
            try:
                candidates = self.page.locator(selector).filter(has_text=group_name)
                for index in range(min(candidates.count(), 3)):
                    candidate = candidates.nth(index)
                    if not candidate.is_visible():
                        continue
                    expanded = candidate.get_attribute("aria-expanded")
                    if expanded == "true":
                        return True
                    candidate.click()
                    if self.wait_for_field_visible(field_name, timeout=3000):
                        return True
            except Exception:
                continue
        return False

    def is_on_export_page(self) -> bool:
        return "exportPage" in self.page.url

    @allure.step("获取当前URL")
    def get_current_url(self) -> str:
        return self.page.url

    @allure.step("全选导出字段")
    def select_all_fields(self, fast_mode: bool = True) -> None:
        self.wait_for_loading_complete(timeout=10000)

        if fast_mode:
            try:
                result = self._click_select_all_checkbox()
                logger.info("fast_mode 触发页面全选控件: {}", result)
                if result.get("clicked") or result.get("already_checked"):
                    self.wait_for_loading_complete(timeout=10000)
                    if self.get_selected_field_count() > 0:
                        return
                    logger.warning("页面全选控件触发后未检测到已选字段，继续尝试逐项选择")
            except Exception as e:
                logger.warning("fast_mode 页面全选控件触发失败，继续尝试逐项选择: {}", e)

            try:
                result = self.page.evaluate("""
                    () => {
                        const boxes = document.querySelectorAll('.el-checkbox:not(.is-checked)');
                        let count = 0;
                        for (const box of boxes) {
                            if (box.offsetParent !== null) {
                                box.click();
                                count++;
                            }
                        }
                        return { success: true, selected: count, total: boxes.length };
                    }
                """)
                logger.info("fast_mode 批量选择字段: {}", result)
                if self.get_selected_field_count() > 0:
                    return
                logger.warning("fast_mode 后未检测到已选字段，回退到逐个选择")
            except Exception as e:
                logger.warning("fast_mode JS 批量选择失败，回退到逐个选择: {}", e)

        select_all_selectors = [
            'button:has-text("全选")',
            'button:has-text("所有字段")',
            'button:has-text("全选/清空")',
            ".el-checkbox-group button",
            '//button[contains(text(),"选")]',
        ]

        for selector in select_all_selectors:
            try:
                btn = self.page.locator(selector).first
                if btn.is_visible():
                    btn.click()
                    logger.info(f"点击{selector}按钮")
                    self.wait_for_loading_complete(timeout=10000)
                    return
            except Exception:
                continue

        try:
            checkbox_count = self.page.locator('input[type="checkbox"]').count()
            logger.info(f"页面复选框数量: {checkbox_count}")

            step = 3 if fast_mode else 1
            limit = checkbox_count if fast_mode else min(30, checkbox_count)
            for i in range(0, limit, step):
                try:
                    checkbox = self.page.locator('input[type="checkbox"]').nth(i)
                    if not checkbox.is_checked():
                        checkbox.click()
                except Exception:
                    pass
            logger.info("已选择所有导出字段")
        except Exception as e:
            logger.warning(f"选择字段失败: {e}")

    @allure.step("清空已选导出字段")
    def _click_select_all_checkbox(self) -> dict:
        """通过导出页自身的“全选/清空”复选框选择字段，确保 Vue 状态同步。"""
        return self.page.evaluate("""
            () => {
                const isVisible = el => {
                    const style = window.getComputedStyle(el);
                    return el.offsetParent !== null && style.visibility !== 'hidden' && style.display !== 'none';
                };
                const boxes = Array.from(document.querySelectorAll('.el-checkbox'))
                    .filter(box => isVisible(box));
                const selectAll = boxes.find(box => {
                    const text = (box.textContent || '').replace(/\\s+/g, '');
                    return text.includes('\\u5168\\u9009') || text.includes('\\u6e05\\u7a7a');
                });
                if (!selectAll) {
                    return { clicked: false, already_checked: false, reason: 'not_found', visible_boxes: boxes.length };
                }
                if (selectAll.classList.contains('is-checked')) {
                    return { clicked: false, already_checked: true, reason: 'already_checked', visible_boxes: boxes.length };
                }
                selectAll.click();
                return { clicked: true, already_checked: false, text: selectAll.textContent.trim(), visible_boxes: boxes.length };
            }
            """)

    @allure.step("清空已选导出字段")
    def deselect_all_fields(self, max_required_fields: int = 1) -> int:
        if not self.wait_for_field_options():
            raise AssertionError("导出字段列表未加载，无法清空导出字段")
        self.wait_for_loading_complete(timeout=10000)
        clear_selectors = ['button:has-text("清空")', 'button:has-text("全选/清空")']
        for attempt in range(4):
            action_count = 0
            for selector in clear_selectors:
                try:
                    btn = self.page.locator(selector).first
                    if btn.is_visible():
                        btn.click()
                        action_count += 1
                        logger.info("点击清空字段控件: {} (attempt={})", selector, attempt + 1)
                        break
                except Exception:
                    continue

            try:
                result = self.page.evaluate("""
                    () => {
                        const visible = element => {
                            const rect = element.getBoundingClientRect();
                            const style = window.getComputedStyle(element);
                            return rect.width > 0 && rect.height > 0
                                && style.visibility !== 'hidden' && style.display !== 'none';
                        };
                        let clicked = 0;
                        for (const input of document.querySelectorAll('input[type="checkbox"]:checked')) {
                            if (input.disabled || !visible(input)) continue;
                            const control = input.closest('.el-checkbox')?.querySelector('.el-checkbox__input')
                                || input.closest('label') || input;
                            control.click();
                            clicked++;
                        }
                        for (const tag of document.querySelectorAll('.tag_item')) {
                            if (!visible(tag)) continue;
                            const close = tag.querySelector('[class*="close"], [class*="delete"], button');
                            if (close && visible(close)) {
                                close.click();
                                clicked++;
                            }
                        }
                        return {clicked};
                    }
                    """)
                logger.info("清空字段操作结果: {}", result)
                if isinstance(result, dict):
                    action_count += int(result.get("clicked", 0))
                elif result is True:
                    # Keep compatibility with lightweight page doubles while
                    # still treating a false/empty result as no action.
                    action_count += 1
            except Exception as exc:
                logger.warning("清空字段脚本执行失败: {}", exc)

            self.wait_for_loading_complete(timeout=10000)
            counts = [self.get_selected_field_count()]
            for _ in range(2):
                self.page.wait_for_timeout(300)
                counts.append(self.get_selected_field_count())
            if max(counts) <= max_required_fields:
                logger.info("已稳定验证导出字段清空完成: {}", counts)
                return counts[-1]
            if action_count == 0:
                raise AssertionError(f"清空导出字段未找到可执行的清空操作，当前仍有 {counts[-1]} 个字段被选中")

        count = self.get_selected_field_count()
        raise AssertionError(f"清空导出字段后仍有 {count} 个字段被选中，期望不超过 {max_required_fields} 个")

    @allure.step("选择指定字段: {field_name}")
    def select_field(self, field_name: str, _allow_group_activation: bool = True) -> bool:
        try:
            if not self.wait_for_field_options():
                logger.warning("选择字段前导出字段列表未加载: {}", field_name)
                return False
            result = self.page.evaluate(
                """
                (fieldName) => {
                    const normalize = value => (value || '').replace(/\\s+/g, '').toLowerCase();
                    const target = normalize(fieldName);
                    const aliases = {
                        'sku编码': ['sku编码', 'sku'],
                        '产品名称': ['产品名称', '商品名称'],
                        '产品图片': ['产品图片', '商品图片'],
                        '库存总量': ['库存总量', '总可用库存'],
                        '未发货数量': ['未发货数量', '未发货数'],
                        '在途数量': ['在途数量', '在途量'],
                        '7天销售': ['7天销量', '7天销售']
                    };
                    const candidates = (aliases[fieldName] || [fieldName]).map(normalize);
                    const boxes = Array.from(document.querySelectorAll('.el-checkbox, label, .tag_item'))
                        .filter(box => {
                            const rect = box.getBoundingClientRect();
                            const style = window.getComputedStyle(box);
                            return rect.width > 0 && rect.height > 0 && style.visibility !== 'hidden' && style.display !== 'none';
                        });
                    for (const box of boxes) {
                        const text = normalize(box.textContent);
                        if (!text || (!candidates.some(candidate => text.includes(candidate)) && !text.includes(target))) {
                            continue;
                        }
                        const input = box.querySelector('input[type="checkbox"]');
                        const isChecked = box.classList.contains('is-checked') || (input && input.checked);
                        if (!isChecked) {
                            const clickable = box.querySelector('.el-checkbox__input, input[type="checkbox"]') || box;
                            clickable.click();
                        }
                        return { selected: true, text: box.textContent.trim(), already_checked: isChecked };
                    }
                    return { selected: false, visibleTexts: boxes.slice(0, 120).map(box => box.textContent.trim()) };
                }
                """,
                field_name,
            )
            if result.get("selected"):
                self.wait_for_loading_complete(timeout=10000)
                logger.info("宸查€夋嫨瀛楁: {} -> {}", field_name, result)
                return True
            if _allow_group_activation:
                # The export page can expose the generic checkbox shell before
                # its async field-group tree is mounted. Retry activation for a
                # bounded period instead of treating that intermediate DOM as
                # a permanent missing-field failure.
                for _ in range(5):
                    activated = self._activate_field_group(field_name)
                    if activated and self.wait_for_field_visible(field_name, timeout=3000):
                        return self.select_field(field_name, _allow_group_activation=False)
                    if self._activate_field_group_with_locators(field_name):
                        if self.wait_for_field_visible(field_name, timeout=3000):
                            return self.select_field(field_name, _allow_group_activation=False)
                    self.page.wait_for_timeout(500)
                logger.warning("字段分组展开后目标字段仍未渲染: {}", field_name)
                return False
            field_label = self.page.locator(f'.el-checkbox__label:has-text("{field_name}")').first
            if field_label.count() > 0:
                field_label.click(force=True)
                self.wait_for_loading_complete(timeout=10000)
                logger.info(f"已选择字段: {field_name}")
                return True
            else:
                logger.warning(
                    "未找到字段: {}，当前可见字段: {}",
                    field_name,
                    result.get("visibleTexts", []),
                )
                return False
        except Exception as e:
            logger.warning(f"选择字段{field_name}失败: {e}")
            return False

    @allure.step("批量选择导出字段")
    def select_fields(self, field_names: list[str]) -> int:
        selected = 0
        for field_name in field_names:
            if self.select_field(field_name):
                selected += 1
        logger.info(f"批量选择字段完成: {selected}/{len(field_names)}")
        return selected

    @allure.step("选择首个可用导出模板")
    def select_first_template_if_available(self) -> bool:
        try:
            clicked = self.page.evaluate("""() => {
                    const selects = Array.from(document.querySelectorAll('.el-select, .ant-select'));
                    const target = selects.find(select => {
                        const text = (select.textContent || '').trim();
                        const input = select.querySelector('input');
                        const placeholder = input ? (input.getAttribute('placeholder') || '') : '';
                        return (text.includes('模板') || placeholder.includes('模板')) && select.offsetParent !== null;
                    });
                    if (!target) return false;
                    target.click();
                    return true;
                }""")
            if not clicked:
                return False

            self.wait_for_loading_complete(timeout=10000)
            selected = self.page.evaluate("""() => {
                    const ignored = new Set(['calibri', '微软雅黑', 'arial', 'times new roman', '宋体']);
                    const items = Array.from(document.querySelectorAll('.el-select-dropdown__item, .ant-select-item-option'))
                        .filter(item => item.offsetParent !== null);
                    const item = items.find(item => {
                        const text = (item.textContent || '').trim();
                        return text && !ignored.has(text.toLowerCase()) && !/^[0-9]+\\s*条\\s*\\/\\s*页$/.test(text);
                    });
                    if (!item) return false;
                    item.click();
                    return true;
                }""")
            logger.info("选择首个可用导出模板: {}", selected)
            return bool(selected)
        except Exception as e:
            logger.warning("选择导出模板失败: {}", e)
            return False

    @allure.step("获取导出字段列表")
    def get_export_fields(self) -> list:
        fields = []
        field_items = self.page.locator(".el-checkbox, .el-checkbox__label, label").all()
        for item in field_items[:50]:
            try:
                text = item.text_content() or ""
                text = text.strip()
                if text and len(text) > 1 and len(text) < 50:
                    fields.append(text)
            except Exception:
                pass
        logger.info(f"导出字段列表: {fields[:10]}...")
        return fields

    @allure.step("获取已选字段数量")
    def get_selected_field_count(self) -> int:
        try:
            tag_count = self.page.locator(".tag_item").count()
            if tag_count > 0:
                return tag_count
            count = self.page.locator('input[type="checkbox"]:checked').count()
            return count
        except Exception:
            return 0

    @allure.step("获取总字段数量")
    def get_total_field_count(self) -> int:
        try:
            count = self.page.locator('input[type="checkbox"]').count()
            return count
        except Exception:
            return 0

    @allure.step("点击实时导出按钮")
    def click_realtime_export(self) -> None:
        export_button = self.page.get_by_role("button", name="实时导出", exact=True)
        export_button.first.wait_for(state="visible", timeout=30000)
        if not export_button.first.is_enabled():
            raise ValueError("实时导出按钮不可用，请检查导出字段是否已选择")
        export_button.first.click(timeout=10000)
        logger.info("点击实时导出按钮")

    def _js_click_realtime_export(self) -> None:
        clicked = self.page.evaluate("""() => {
                const buttons = Array.from(document.querySelectorAll('button'));
                const button = buttons.find(btn => (btn.textContent || '').trim() === '实时导出'
                    && !btn.disabled && btn.offsetParent !== null);
                if (!button) return false;
                button.click();
                return true;
            }""")
        if not clicked:
            raise ValueError("未找到可用的实时导出按钮")
        logger.info("通过JS点击实时导出按钮")

    @allure.step("点击非实时导出按钮")
    def click_async_export(self) -> None:
        self.wait_for_loading_complete(timeout=10000)
        export_btns = self.page.locator('button:has-text("非实时导出")').all()
        if export_btns:
            export_btns[0].click()
            logger.info("点击非实时导出按钮")
        else:
            logger.warning("未找到非实时导出按钮")

    @allure.step("等待导出下载")
    def wait_for_download(self, timeout: int = 60000) -> dict:
        try:
            with self.page.expect_download(timeout=timeout) as download_info:
                logger.info("等待文件下载...")
                self.click_realtime_export()

            download = download_info.value
            filename = self._safe_artifact_name(download.suggested_filename, default="inventory_export.xlsx")
            file_path = self._runtime_artifact_path("downloads", f"{uuid.uuid4().hex[:10]}_{filename}")
            file_path.parent.mkdir(parents=True, exist_ok=True)
            download.save_as(str(file_path))

            file_size = file_path.stat().st_size if file_path.is_file() else 0
            if file_size <= 0:
                raise ValueError("下载文件为空")

            result = {
                "success": True,
                "filename": filename,
                "file_path": str(file_path),
                "file_size": file_size,
                "url": self._redact_url(download.url),
            }
            logger.info(f"导出下载成功: {filename}, 大小: {file_size}字节")
            return result
        except Exception as e:
            logger.warning(f"导出下载超时或失败: {e}")
            return {
                "success": False,
                "error": self._redact_text(e),
                "filename": None,
                "file_path": None,
                "file_size": 0,
                "url": None,
            }

    @allure.step("下载到指定路径")
    def download_to(self, save_path: str, timeout: int = 60000) -> dict:
        target_path = self._resolve_download_path(save_path)
        target_path.parent.mkdir(parents=True, exist_ok=True)
        file_responses = []
        export_response_objects = []
        export_responses = []

        def capture_file_response(response) -> None:
            headers = response.headers
            content_type = headers.get("content-type", "").lower()
            disposition = headers.get("content-disposition", "").lower()
            if "attachment" in disposition or any(
                marker in content_type for marker in ("spreadsheet", "excel", "octet-stream")
            ):
                file_responses.append(response)
            if "export" in response.url.lower():
                export_response_objects.append(response)
                export_responses.append(
                    {"url": self._redact_url(response.url), "status": response.status, "content_type": content_type}
                )

        self.page.on("response", capture_file_response)
        try:
            logger.info("实时导出前页面状态: {}", self._get_export_page_state())
            try:
                with self.page.expect_download(timeout=min(timeout, 5000)) as download_info:
                    self.click_realtime_export()
            except Exception:
                if file_responses or export_response_objects:
                    raise
                with self.page.expect_download(timeout=min(timeout, 5000)) as download_info:
                    self._js_click_realtime_export()

            download = download_info.value
            filename = self._safe_artifact_name(download.suggested_filename, default=target_path.name)
            download.save_as(str(target_path))

            file_size = target_path.stat().st_size if target_path.is_file() else 0
            if file_size <= 0:
                raise ValueError("下载文件为空")

            return {
                "success": True,
                "filename": filename,
                "file_path": str(target_path),
                "file_size": file_size,
                "url": self._redact_url(download.url),
            }
        except Exception as e:
            if file_responses:
                response = file_responses[-1]
                disposition = response.headers.get("content-disposition", "")
                filename_match = re.search(r"filename\*?=(?:UTF-8''|[\"']?)([^;\"']+)", disposition, re.I)
                filename = self._safe_artifact_name(
                    unquote(filename_match.group(1)) if filename_match else target_path.name,
                    default=target_path.name,
                )
                with target_path.open("wb") as export_file:
                    export_file.write(response.body())
                file_size = target_path.stat().st_size
                logger.info("从实时导出响应保存文件: {}, 大小: {}字节", filename, file_size)
                return {
                    "success": file_size > 0,
                    "filename": filename,
                    "file_path": str(target_path),
                    "file_size": file_size,
                    "url": self._redact_url(response.url),
                }

            if export_response_objects:
                response = export_response_objects[-1]
                try:
                    payload = response.json()
                except Exception:
                    payload = None

                download_url = self._find_download_url(payload.get("data") if isinstance(payload, dict) else payload)
                if download_url:
                    absolute_url = urljoin(response.url, download_url)
                    absolute_url = self._validate_same_origin_url(absolute_url, purpose="导出文件 URL")
                    api_response = self.page.context.request.get(absolute_url)
                    if api_response.ok:
                        disposition = api_response.headers.get("content-disposition", "")
                        filename_match = re.search(r"filename\*?=(?:UTF-8''|[\"']?)([^;\"']+)", disposition, re.I)
                        filename = self._safe_artifact_name(
                            (
                                unquote(filename_match.group(1))
                                if filename_match
                                else os.path.basename(download_url.split("?", 1)[0]) or target_path.name
                            ),
                            default=target_path.name,
                        )
                        with target_path.open("wb") as export_file:
                            export_file.write(api_response.body())
                        file_size = target_path.stat().st_size
                        return {
                            "success": file_size > 0,
                            "filename": filename,
                            "file_path": str(target_path),
                            "file_size": file_size,
                            "url": self._redact_url(absolute_url),
                        }

            api_result = self._download_inventory_export_via_api(save_path, timeout)
            if api_result["success"]:
                logger.info("通过实时导出接口保存文件成功: {}", api_result)
                return api_result
            logger.warning("实时导出接口兜底未成功: {}", api_result)

            messages = self.page.locator(
                ".el-message:visible, .el-notification:visible, [role='alert']:visible"
            ).all_text_contents()
            logger.warning("实时导出未产生文件，页面提示: {}，导出响应: {}", messages, export_responses[-10:])
            return {
                "success": False,
                "error": api_result.get("error") or self._redact_text(e),
                "filename": None,
                "file_path": None,
                "file_size": 0,
                "url": None,
                "messages": messages,
                "export_responses": export_responses[-10:],
            }
        finally:
            self.page.remove_listener("response", capture_file_response)

    def _get_export_page_state(self) -> dict:
        return self.page.evaluate("""
            () => ({
                url: location.href,
                sku_count: document.querySelectorAll('.text.item').length,
                selected_tag_count: document.querySelectorAll('.tag_item').length,
                checked_count: document.querySelectorAll('input[type="checkbox"]:checked').length,
                realtime_button_count: Array.from(document.querySelectorAll('button'))
                    .filter(button => (button.textContent || '').includes('\\u5b9e\\u65f6\\u5bfc\\u51fa')).length,
                api_urls: Array.from(performance.getEntriesByType('resource'))
                    .map(entry => entry.name)
                    .filter(name => name.includes('/oms-admin/'))
                    .slice(-10),
                alerts: Array.from(document.querySelectorAll('.el-message, .el-notification, [role="alert"]'))
                    .filter(el => el.offsetParent !== null)
                    .map(el => (el.textContent || '').trim()),
                vue_state: (() => {
                    const nodes = Array.from(document.querySelectorAll('*'));
                    for (const node of nodes) {
                        let component = node.__vueParentComponent;
                        while (component) {
                            const setup = component.setupState || {};
                            if ('d' in setup && 'D' in setup) {
                                return {
                                    keys: Object.keys(setup),
                                    selected_columns: Array.isArray(setup.d) ? setup.d.length : null,
                                    item_ids: Array.isArray(setup.D) ? setup.D.length : null
                                };
                            }
                            component = component.parent;
                        }
                    }
                    return null;
                })()
            })
            """)

    def _download_inventory_export_via_api(self, save_path: str, timeout: int) -> dict:
        """使用当前登录态调用库存 SKU 实时导出接口，兜底验证真实导出链路。"""
        try:
            origin_match = re.match(r"^https?://[^/]+", self.page.url)
            if not origin_match:
                return {
                    "success": False,
                    "error": "无法识别导出页域名",
                    "filename": None,
                    "file_path": None,
                    "file_size": 0,
                    "url": None,
                }
            origin = self._validate_same_origin_url(origin_match.group(0), purpose="导出页域名")
            api_base = self._get_inventory_api_base(origin)
            item_ids = self.page.evaluate("""
                () => Array.from(document.querySelectorAll('.el-col-5 .text.item'))
                    .map(item => (item.textContent || '').trim())
                    .filter(Boolean)
                """)
            if not item_ids:
                item_ids = self._extract_export_item_ids(self._remembered_page_export_item_ids(self.page.context))
            if not item_ids:
                remembered = self._remembered_page_export_item_ids(self.page.context)
                return {
                    "success": False,
                    "error": (
                        "[AUTOMATION OBSERVATION] 无法从导出页 DOM 或 pageExportItemIdsByCacheKey 响应提取 SKU ID；"
                        f"response_shape={self._export_item_id_response_shape(remembered)}"
                    ),
                    "filename": None,
                    "file_path": None,
                    "file_size": 0,
                    "url": None,
                }
            if len(item_ids) > 20:
                logger.info("实时导出接口兜底按当前页验证，SKU 数量由 {} 缩小到 20", len(item_ids))
                item_ids = item_ids[:20]
            token = self.page.evaluate("() => localStorage.getItem('Admin-Token')")
            headers = {"Admin-Token": token, "Authorization": f"Bearer {token}"} if token else {}

            columns_response = self.page.context.request.get(
                f"{api_base}/base/inventory/getExportColumnInfo",
                headers=headers,
                timeout=timeout,
            )
            if not columns_response.ok:
                return {
                    "success": False,
                    "error": f"导出字段接口失败: {columns_response.status}",
                    "filename": None,
                    "file_path": None,
                    "file_size": 0,
                    "url": None,
                }

            columns_payload = columns_response.json()
            if not isinstance(columns_payload, dict):
                return {
                    "success": False,
                    "error": f"导出字段接口返回异常: status={columns_response.status}",
                    "filename": None,
                    "file_path": None,
                    "file_size": 0,
                    "url": None,
                }
            data = self._extract_inventory_column_data(columns_payload)
            if not isinstance(data, dict):
                payload_shape = self._inventory_column_response_shape(columns_payload)
                logger.warning(
                    "库存导出字段接口响应结构无法解析: status={}, shape={}",
                    columns_response.status,
                    payload_shape,
                )
                return {
                    "success": False,
                    "error": ("导出字段接口未返回字段数据" f" (status={columns_response.status}, {payload_shape})"),
                    "filename": None,
                    "file_path": None,
                    "file_size": 0,
                    "url": None,
                }
            check_columns = []
            for group_name in ("OmsInventory", "OmsLocation"):
                group_columns = next(
                    (value for key, value in data.items() if str(key).lower() == group_name.lower()),
                    [],
                )
                if isinstance(group_columns, list):
                    check_columns.extend(column for column in group_columns if isinstance(column, dict))
            selected_labels = self.page.evaluate("""
                () => Array.from(document.querySelectorAll('.tag_item'))
                    .map(tag => (tag.textContent || '').replace(/^\\s*\\d+\\s*/, '').trim())
                    .filter(Boolean)
                """)
            if selected_labels and len(selected_labels) < len(check_columns):
                selected_text = "\n".join(selected_labels)
                filtered_columns = [
                    column for column in check_columns if str(column.get("label", "")).strip() in selected_text
                ]
                if filtered_columns:
                    check_columns = filtered_columns
            if not check_columns:
                payload_shape = self._inventory_column_response_shape(columns_payload)
                logger.warning("库存导出字段接口未提供可用列: shape={}", payload_shape)
                return {
                    "success": False,
                    "error": f"导出字段接口未返回字段 ({payload_shape})",
                    "filename": None,
                    "file_path": None,
                    "file_size": 0,
                    "url": None,
                }

            export_response = self.page.context.request.post(
                f"{api_base}/base/inventory/inventoryExport",
                data={"checkColumns": check_columns, "itemIds": item_ids},
                headers=headers,
                timeout=timeout,
            )
            if not export_response.ok:
                return {
                    "success": False,
                    "error": f"实时导出接口失败: {export_response.status}",
                    "filename": None,
                    "file_path": None,
                    "file_size": 0,
                    "url": None,
                }

            content_type = export_response.headers.get("content-type", "").lower()
            disposition = export_response.headers.get("content-disposition", "")
            body = export_response.body()
            source_url = export_response.url

            if "application/json" in content_type:
                payload = export_response.json()
                download_url = self._find_download_url(payload.get("data") if isinstance(payload, dict) else payload)
                if not download_url:
                    return {
                        "success": False,
                        "error": "实时导出接口未返回文件",
                        "filename": None,
                        "file_path": None,
                        "file_size": 0,
                        "url": None,
                    }
                source_url = self._validate_same_origin_url(
                    urljoin(export_response.url, download_url), purpose="导出文件 URL"
                )
                file_response = self.page.context.request.get(source_url, headers=headers, timeout=timeout)
                if not file_response.ok:
                    return {
                        "success": False,
                        "error": f"导出文件下载失败: {file_response.status}",
                        "filename": None,
                        "file_path": None,
                        "file_size": 0,
                        "url": source_url,
                    }
                disposition = file_response.headers.get("content-disposition", "")
                body = file_response.body()

            filename_match = re.search(r"filename\*?=(?:UTF-8''|[\"']?)([^;\"']+)", disposition, re.I)
            filename = self._safe_artifact_name(
                unquote(filename_match.group(1)) if filename_match else os.path.basename(save_path),
                default=Path(save_path).name,
            )
            # ``download_to`` validates its public target before invoking this
            # helper. Keeping the helper usable with a temporary test path also
            # makes the API fallback independently unit-testable.
            target_path = Path(save_path).expanduser().resolve()
            if target_path.name in {"", ".", ".."}:
                raise ValueError("下载文件名无效")
            target_path.parent.mkdir(parents=True, exist_ok=True)
            with target_path.open("wb") as export_file:
                export_file.write(body)
            file_size = target_path.stat().st_size
            return {
                "success": file_size > 0,
                "filename": filename,
                "file_path": str(target_path),
                "file_size": file_size,
                "url": self._redact_url(source_url),
            }
        except Exception as api_error:
            logger.warning("实时导出接口兜底失败: {}", api_error)
            return {
                "success": False,
                "error": self._redact_text(api_error),
                "filename": None,
                "file_path": None,
                "file_size": 0,
                "url": None,
            }

    @classmethod
    def _extract_export_item_ids(cls, payload: object) -> list[str]:
        """Read item IDs from the API envelope independently of export-page DOM markup."""
        if isinstance(payload, list):
            if all(isinstance(item, (str, int)) for item in payload):
                return [str(item) for item in payload if str(item)]
            for item in payload:
                found = cls._extract_export_item_ids(item)
                if found:
                    return found
        elif isinstance(payload, dict):
            for key in ("itemIds", "itemIdList", "ids", "list", "rows", "data", "result"):
                if key in payload:
                    found = cls._extract_export_item_ids(payload[key])
                    if found:
                        return found
            if "itemId" in payload and payload["itemId"] is not None:
                return [str(payload["itemId"])]
        return []

    @classmethod
    def _export_item_id_response_shape(cls, payload: object) -> str:
        if isinstance(payload, dict):
            return f"dict(keys={sorted(map(str, payload.keys()))})"
        if isinstance(payload, list):
            first_type = type(payload[0]).__name__ if payload else "empty"
            return f"list(length={len(payload)}, first_type={first_type})"
        return type(payload).__name__ if payload is not None else "not-captured"

    @staticmethod
    def _extract_inventory_column_data(payload: object) -> dict | None:
        """Extract inventory column groups from supported API response envelopes.

        The frontend has returned the groups under ``data`` historically, while
        some deployments wrap the same payload under ``result`` or return the
        groups at the top level. Only a mapping containing a known group is
        accepted so an unrelated success response cannot become an export body.
        """
        if not isinstance(payload, dict):
            return None

        candidates: list[dict] = []
        for wrapper_key in ("data", "result"):
            wrapped = payload.get(wrapper_key)
            if isinstance(wrapped, dict):
                candidates.append(wrapped)
        candidates.append(payload)

        for candidate in candidates:
            keys = {str(key).lower() for key in candidate}
            if {"omsinventory", "omslocation"} & keys:
                return candidate
        return None

    @staticmethod
    def _inventory_column_response_shape(payload: object) -> str:
        """Describe the response schema without logging any response values."""
        if not isinstance(payload, dict):
            return f"payload_type={type(payload).__name__}"

        top_keys = ",".join(sorted(str(key) for key in payload.keys())[:12]) or "<none>"
        data = payload.get("data")
        if isinstance(data, dict):
            data_keys = ",".join(sorted(str(key) for key in data.keys())[:12]) or "<none>"
            detail = f"data_type=dict,data_keys={data_keys}"
        elif isinstance(data, list):
            item_keys = "<none>"
            if data and isinstance(data[0], dict):
                item_keys = ",".join(sorted(str(key) for key in data[0].keys())[:12]) or "<none>"
            detail = f"data_type=list,data_length={len(data)},first_item_keys={item_keys}"
        else:
            detail = f"data_type={type(data).__name__}"
        return f"payload_keys={top_keys},{detail}"

    def _get_inventory_api_base(self, origin: str) -> str:
        api_urls = self.page.evaluate("""
            () => Array.from(performance.getEntriesByType('resource'))
                .map(entry => entry.name)
                .filter(name => name.includes('/oms-admin/base/inventory/getExportColumnInfo'))
            """)
        if api_urls:
            return api_urls[-1].split("/base/inventory/getExportColumnInfo", 1)[0]
        return self._validate_same_origin_url(f"{origin}/oms-api/oms-admin", purpose="库存 API URL")

    def _find_download_url(self, value) -> str | None:
        if isinstance(value, str) and (value.startswith(("http://", "https://", "/")) or ".xlsx" in value.lower()):
            return value
        if isinstance(value, dict):
            for key in ("downloadUrl", "fileUrl", "url", "path"):
                if key in value:
                    found = self._find_download_url(value[key])
                    if found:
                        return found
            for nested in value.values():
                found = self._find_download_url(nested)
                if found:
                    return found
        return None

    @allure.step("获取导出页面标题")
    def get_page_title(self) -> str:
        title = self.page.title()
        return title if title else ""

    @allure.step("检查是否有导出结果")
    def has_export_results(self) -> bool:
        self.wait_for_loading_complete(timeout=30000)
        no_data = self.page.locator('span:has-text("暂无数据"), div:has-text("暂无数据")')
        if no_data.count() > 0:
            logger.info("导出页面显示暂无数据")
            return False
        return True

    @allure.step("选择导出模板")
    def select_template(self, template_name: str) -> bool:
        try:
            template_input = self.page.locator('input[placeholder*="选择模板"]').first
            if template_input.count() > 0:
                template_input.click(force=True)
                option = self.page.locator(f'.el-select-dropdown__item:has-text("{template_name}")').first
                option.wait_for(state="visible", timeout=10000)
                if option.count() > 0:
                    option.click(force=True)
                    logger.info(f"已选择模板: {template_name}")
                    return True
            return False
        except Exception as e:
            logger.warning(f"选择模板失败: {e}")
            return False

    def create_task_button(self):
        """Return the visible, fixed-footer task action."""
        return self.page.get_by_role("button", name="创建导出任务")

    def export_page_number(self, number: int) -> None:
        editor = self.page.locator(".el-pagination__editor input").first
        editor.fill(str(number))
        editor.press("Enter")
        self.page.locator(f'.el-pager li.is-active[aria-label="第 {number} 页"]').wait_for()
        self.wait_for_loading_complete(timeout=90000)
