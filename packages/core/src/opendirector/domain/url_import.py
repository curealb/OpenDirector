from opendirector.domain.projects import ProjectError

MAX_DOWNLOAD_SECONDS = 15 * 60
MAX_DOWNLOAD_BYTES = 512 * 1024 * 1024

URL_IMPORT_MESSAGES = {
    'url_import_invalid': ('请输入有效的视频网页链接。', 'Enter a valid link to a video page.'),
    'url_import_private': ('不能从本机或局域网地址下载视频。',
                           'Videos cannot be downloaded from this computer or the local network.'),
    'url_import_unsupported': ('不支持该网站或该视频的下载方式，请改为下载后从本地导入。',
                               'This site or video cannot be downloaded here. Download the video and import the file instead.'),
    'url_import_failed': ('无法从该链接下载视频。', 'Could not download the video from this link.'),
    'url_import_timeout': ('下载超时，请改为下载后从本地导入。', 'The download timed out. Download the video and import the file instead.'),
    'url_import_unavailable': ('未安装链接下载组件 yt-dlp，请重新安装 OpenDirector 后重试。',
                               'The link download component yt-dlp is not installed. Reinstall OpenDirector and try again.'),
    'url_import_playlist': ('该链接是播放列表或合集，请改用单个视频的链接。',
                            'This link is a playlist or collection. Use the link of a single video.'),
    'url_import_live': ('不能下载正在直播或尚未开始的视频。', 'Live or upcoming streams cannot be downloaded.'),
    'url_import_too_long': (f'视频超过 {MAX_DOWNLOAD_SECONDS // 60} 分钟，请先截取需要参考的片段。',
                            f'The video is longer than {MAX_DOWNLOAD_SECONDS // 60} minutes. Trim the part you want to reference first.'),
    'url_import_too_large': (f'视频文件超过 {MAX_DOWNLOAD_BYTES // (1024 * 1024)} MB，请改用较短或较低清晰度的版本。',
                             f'The video file is larger than {MAX_DOWNLOAD_BYTES // (1024 * 1024)} MB. Use a shorter or lower-resolution version.'),
    'url_import_cancelled': ('已取消下载。', 'The download was cancelled.'),
    'url_import_handle_conflict': ('该上传句柄已取消或已用于其他链接，请使用新的句柄。',
                                   'This upload handle was cancelled or already used for another link. Use a new handle.'),
    'url_import_operation_conflict': ('该操作标识已用于其他链接，请换一个操作标识。',
                                      'This operation ID was already used with a different link. Use a new operation ID.'),
}

URL_IMPORT_STATUS = {'url_import_unavailable': 503, 'url_import_cancelled': 499, 'url_import_handle_conflict': 409,
                     'url_import_operation_conflict': 409, 'url_import_timeout': 504}

DETAIL_SEPARATOR = '：'


def url_import_error(code: str, detail: str = '') -> ProjectError:
    message = URL_IMPORT_MESSAGES[code][0]
    if detail:
        message = message.rstrip('。') + DETAIL_SEPARATOR + detail
    return ProjectError(message, URL_IMPORT_STATUS.get(code, 422), code=code)


def url_import_message(code: str | None, language: str | None, message: str = '') -> str | None:
    messages = URL_IMPORT_MESSAGES.get(code or '')
    if messages is None:
        return None
    english = (language or '').lower().startswith('en')
    text = messages[1 if english else 0]
    detail = message.partition(DETAIL_SEPARATOR)[2].strip()
    return f'{text} {detail}' if english and detail else (message if detail else text)
