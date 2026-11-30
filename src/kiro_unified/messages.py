"""Bounded canonical multimodal messages; image URLs and file reads are not implicit."""
from __future__ import annotations
import base64
import binascii
import json

MAX_IMAGE_BYTES = 1_048_576
MAX_IMAGES = 4
MAX_MESSAGES_BYTES = 1_500_000
IMAGE_MIMES = frozenset({'image/png', 'image/jpeg', 'image/gif', 'image/webp'})


def image_payload(value: object) -> dict[str, str]:
    if not isinstance(value, dict) or set(value) != {'mimeType', 'data'}:
        raise ValueError('An image must contain only mimeType and inline base64 data.')
    mime, data = value.get('mimeType'), value.get('data')
    if not isinstance(mime, str) or mime not in IMAGE_MIMES or not isinstance(data, str):
        raise ValueError('Images must be inline PNG, JPEG, GIF or WebP data.')
    if len(data) > ((MAX_IMAGE_BYTES + 2) // 3) * 4:
        raise ValueError('Resize each image to at most 1 MiB before attaching it.')
    try:
        raw = base64.b64decode(data, validate=True)
    except (ValueError, binascii.Error):
        raise ValueError('Image data is not valid base64.') from None
    valid = {'image/png': raw.startswith(b'\x89PNG\r\n\x1a\n'),
             'image/jpeg': raw.startswith(b'\xff\xd8\xff'),
             'image/gif': raw.startswith((b'GIF87a', b'GIF89a')),
             'image/webp': raw.startswith(b'RIFF') and raw[8:12] == b'WEBP'}[mime]
    if not valid or not raw or len(raw) > MAX_IMAGE_BYTES:
        raise ValueError('Image bytes do not match the declared supported image format.')
    return {'mimeType': mime, 'data': data}


def canonical_messages(messages: object) -> list[dict]:
    if not isinstance(messages, list) or len(messages) > 4096:
        raise ValueError('Messages must be a bounded list.')
    output, images, image_bytes = [], 0, 0
    for message in messages:
        if not isinstance(message, dict) or set(message) - {'role', 'content', 'images'} or not {'role', 'content'} <= set(message):
            raise ValueError('Messages contain only role, text content and optional images.')
        role, content = message['role'], message['content']
        if role not in {'system', 'user', 'assistant', 'tool'} or not isinstance(content, str):
            raise ValueError('Invalid message role or text content.')
        row = {'role': role, 'content': content}
        if 'images' in message:
            if role != 'user' or not isinstance(message['images'], list) or not 1 <= len(message['images']) <= MAX_IMAGES:
                raise ValueError('Only user messages may contain one to four inline images.')
            row['images'] = [image_payload(value) for value in message['images']]
            images += len(row['images'])
            image_bytes += sum(len(base64.b64decode(value['data'])) for value in row['images'])
        output.append(row)
    if images > MAX_IMAGES or image_bytes > MAX_IMAGE_BYTES:
        raise ValueError('The retained conversation supports at most four images totaling 1 MiB; compact before adding more.')
    if len(json.dumps(output, ensure_ascii=False, allow_nan=False).encode('utf-8')) > MAX_MESSAGES_BYTES:
        raise ValueError('Conversation context exceeds its bounded input limit; compact before continuing.')
    return output


def text_messages(messages: list[dict]) -> list[dict]:
    """Text metadata for CLI prompts; actual image bytes travel via native attachments."""
    output, index = [], 0
    for message in messages:
        suffix = ''
        for image in message.get('images', []):
            index += 1
            suffix += '\n[Attached image ' + str(index) + ': ' + image['mimeType'] + ']'
        output.append({'role': message['role'], 'content': message['content'] + suffix})
    return output
