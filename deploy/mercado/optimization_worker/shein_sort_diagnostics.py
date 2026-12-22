"""Passive SHEIN sorting diagnostics. No image, page content or coordinates at rest."""
import base64
import io
import json
import re

from PIL import Image

# Only the active sorting window can inspect a large native screenshot receipt.
MAX_CAPTURE_EVENT = 12 * 1024 * 1024
MARKERS = frozenset("""
    focus_timeout target_changed binding_conflict binding_failed handoff_ready
    popup_closed screenshot located expand_sent select_sent verified begin_sent first_batch terminal
    receiver_missing receiver_retry ax_target image_target space_start space_sent space_failed
    capture_start model_visible model_missing model_unreadable
    button_found button_missing button_ambiguous already_selected
    expand_start expand_failed menu_open menu_closed menu_unknown
    option_found option_missing option_ambiguous select_start select_failed
    verify_pending verify_mismatch verify_stale verify_unknown
""".split())


def sort_events(message):
    if not isinstance(message, str):
        return []
    return [m for m in re.findall(r'^SHEIN_SORT:([a-z_]+)$', message[:8192], re.MULTILINE)
            if m in MARKERS][:8]


def _image_blocks(blocks):
    for block in blocks[:16]:
        if not isinstance(block, dict):
            continue
        yield block
        text = block.get('text')
        if block.get('type') == 'text' and isinstance(text, str) and text.lstrip().startswith('{'):
            try:
                wrapped = json.loads(text)
            except (ValueError, RecursionError):
                continue
            if isinstance(wrapped, dict) and isinstance(wrapped.get('content'), list):
                yield from wrapped['content'][:16]


def capture_status(result):
    blocks = result.get('content') if isinstance(result, dict) else None
    if not isinstance(blocks, list):
        return 'result_unknown'
    status = 'no_image'
    for block in _image_blocks(blocks):
        if not isinstance(block, dict) or block.get('type') not in ('image', 'input_image'):
            continue
        status = 'image_invalid'
        data = block.get('data')
        if block['type'] == 'input_image':
            url = block.get('image_url')
            if not isinstance(url, str) or not url.startswith(('data:image/jpeg;base64,','data:image/png;base64,')):
                continue
            data = url.split(',', 1)[1]
        elif block.get('mimeType') not in ('image/png', 'image/jpeg'):
            continue
        if not isinstance(data, str) or len(data) > MAX_CAPTURE_EVENT:
            continue
        try:
            raw = base64.b64decode(data, validate=True)
            with Image.open(io.BytesIO(raw), formats=('PNG', 'JPEG')) as image:
                if image.width * image.height > 16_000_000:
                    return 'image_too_large'
                image.load()
                return 'image_decoded'
        except (ValueError, OSError, SyntaxError, Image.DecompressionBombError):
            continue
    return status


class SortDiagnostics:
    """Keep model observations independent from the tool's delivery receipts."""

    def __init__(self):
        self.active = False
        self.pending_input = None
        self.missing = None

    def extension(self, event):
        if event == 'switch':
            self.missing = 'stopped_before_capture'
            self.active = True
        if event in ('armed','collecting'):
            self.missing = None
            self.active = False
            self.pending_input = None

    def interruption(self):
        return self.missing

    def observe(self, marker):
        if marker == 'handoff_ready':
            self.active = True
        if marker in ('ax_target','model_visible','model_missing','model_unreadable','first_batch'):
            self.missing = None
        if marker == 'capture_start' and self.missing:
            self.missing = 'capture_unconfirmed'
        if marker == 'capture_start':
            self.active = True
        if marker in ('expand_start', 'select_start', 'space_start'):
            self.pending_input = marker.split('_')[0]
        elif marker in ('space_sent', 'space_failed', 'expand_sent', 'select_sent', 'expand_failed', 'select_failed',
                        'menu_open', 'menu_closed', 'menu_unknown', 'verify_pending'):
            self.pending_input = None
        if marker in ('terminal', 'begin_sent', 'verified', 'first_batch'):
            self.active = False
            self.pending_input = None

    def receipt(self, signal, item):
        if not self.active or signal[0] != 'browser_end':
            return
        action, status, _ = signal[1].split(':')
        if action in ('getScreenshot','getAXStateAndScreenshot','screenshot'):
            value = capture_status(item.get('result')) if status == 'returned' else 'tool_' + status
            if self.missing:
                self.missing = 'model_visibility_unknown' if value == 'image_decoded' else None
            return 'sort_capture', value
        if action == 'pressKey' and self.pending_input == 'space':
            self.pending_input = None
            return 'sort_keyboard', 'expand:' + status
        if action == 'click' and self.pending_input in ('expand', 'select'):
            target, self.pending_input = self.pending_input, None
            return 'sort_mouse', target + ':' + status
