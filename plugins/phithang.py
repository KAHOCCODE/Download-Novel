"""Phi Thăng: tải theo mục lục, bắt đầu từ chương được chọn."""
import hashlib
import re
from pathlib import Path
from urllib.parse import urljoin, urlsplit

import aiohttp

import utils
from core.storage import atomic_text, atomic_json, read_json
from plugins.base import BaseCrawler


def canonical(url):
    try:
        parts = urlsplit(url.strip())
    except ValueError:
        return ''
    if parts.scheme not in ('http', 'https') or parts.netloc.lower() not in (
            'phithang.com', 'www.phithang.com'):
        return ''
    if not re.fullmatch(r'/novel/[\w%-]+(?:/[\w%-]+)?/?', parts.path):
        return ''
    return 'https://phithang.com' + parts.path.rstrip('/') + '/'


def label(soup, selector):
    node = soup.select_one(selector)
    return node.get_text(' ', strip=True) if node else ''


def catalogue(soup, root):
    title = label(soup, '.wn-novel-header__title')
    count = re.search(r'[\d.,]+', label(soup, '.wn-chapter-list__title'))
    links = []
    for node in soup.select('a.wn-chapter-item[href]'):
        link = canonical(urljoin(root, node['href']))
        if not link.startswith(root) or link == root:
            raise RuntimeError('Mục lục chứa liên kết không thuộc truyện.')
        links.append(link)
    expected = int(re.sub(r'\D', '', count.group())) if count else 0
    if not title or not links or len(links) != expected or len(set(links)) != expected:
        raise RuntimeError(f'Mục lục không đầy đủ hoặc trùng link ({len(set(links))}/{expected}).')
    first = next((a for a in soup.select('a[href]') if
                  'bắt đầu đọc' in a.get_text(' ', strip=True).casefold()), None)
    if first and canonical(urljoin(root, first['href'])) == links[-1]:
        links.reverse()
    return title, label(soup, '.wn-author-link'), links


def chapter_text(soup, root):
    title = label(soup, '.wn-reader__title')
    book = soup.select_one('.wn-reader__novel-link[href]')
    body = soup.select_one('.wn-reader__content')
    if not title or not body or not book or canonical(urljoin(root, book['href'])) != root:
        raise RuntimeError('Không xác nhận được trang chương Phi Thăng.')
    for node in body.select('button, script, style, noscript, iframe, form, .wch-box, '
                            '.wic-bubble, .adsbygoogle, [hidden]'):
        node.decompose()
    for br in body.find_all('br'):
        br.replace_with('\n')
    paragraphs = body.select('p.wic-para') or body.select('p')
    lines = [p.get_text().strip() for p in paragraphs]
    text = '\n\n'.join(line for line in lines if line)
    if not text:
        raise RuntimeError(f'Không có nội dung đọc được ở {title}.')
    return title, f'{title}\n\n{text}\n'


class PhiThangCrawler(BaseCrawler):
    display_name = 'Phi Thăng'
    priority = 200

    def can_handle(self, url):
        return bool(canonical(url))

    def get_supported_sources(self):
        return [{'name': self.display_name, 'domain': 'phithang.com', 'provider': 'HTTP'}]

    async def start_download(self, url, save_folder):
        start = canonical(url)
        if not start:
            raise ValueError('Cần link bộ truyện hoặc chương trên phithang.com.')
        root = '/'.join(start.split('/')[:5]) + '/'
        async with aiohttp.ClientSession(headers=self.headers) as session:
            await self.checkpoint()
            self.track_url(root, 0)
            title, author, links = catalogue(await self.fetch_soup(session, root), root)
            if start != root and start not in links:
                raise RuntimeError('Không tìm thấy chương đã chọn trong mục lục.')
            offset = 0 if start == root else links.index(start)
            total = len(links) - offset
            key = hashlib.sha256(root.encode()).hexdigest()[:10]
            folder = Path(save_folder) / f'{utils.safe_filename(title)[:75]}_{key}'
            folder.mkdir(parents=True, exist_ok=True)
            utils.save_metadata(str(folder), title, author=author, url=root)
            state = folder / '.noveldownloader' / 'phithang.json'
            saved = read_json(state, {})
            self.log(f'{title} · tải từ mục {offset + 1} đến {len(links)}.')
            self.report_progress(title=title, total=total, current=0, output_path=str(folder))
            for index, link in enumerate(links[offset:], offset + 1):
                await self.checkpoint()
                self.track_url(link, 0)
                prefix = f'{index:04d}_'
                entry = saved.get(link, {})
                name = entry.get('name', '')
                if name.startswith(prefix) and Path(name).name == name:
                    path = folder / name
                    if path.is_file() and hashlib.sha256(path.read_bytes()).hexdigest() == entry.get('sha256'):
                        self.report_progress(current=index-offset, status=f'Đã có {index}/{len(links)}')
                        continue
                self.report_progress(status=f'Đang tải {index}/{len(links)}', chapter_title=f'Mục {index}')
                chapter, data = chapter_text(await self.fetch_soup(session, link), root)
                name = prefix + utils.safe_filename(chapter)[:105] + '.txt'
                target = folder / name
                await self.checkpoint()
                if target.exists() and target.read_bytes() != data.encode('utf-8'):
                    raise RuntimeError(f'Tệp đã có nội dung khác, giữ nguyên để kiểm tra: {target}')
                atomic_text(target, data)
                saved[link] = {'name': name, 'sha256': hashlib.sha256(data.encode()).hexdigest()}
                atomic_json(state, saved)
                self.report_progress(current=index-offset, chapter_title=chapter,
                                     status=f'Đã lưu {index}/{len(links)}')
        return {'completed': True, 'output_path': str(folder)}
