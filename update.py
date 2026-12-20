"""Refresh the public Douban and IMDb film ranking."""
from collections import Counter, defaultdict
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
import json
import os
from pathlib import Path
import re
import subprocess
import time
from urllib.parse import urlencode, urlsplit

from bs4 import BeautifulSoup


ROOT = Path(__file__).resolve().parent
DOUBAN = 'https://movie.douban.com/top250'
WIKIDATA = 'https://query.wikidata.org/sparql'
OMDB = 'https://www.omdbapi.com/'
CANDIDATE_LIMIT = 250
USER_AGENT = 'genlier/movie-scoreboard (https://github.com/genlier/movie-scoreboard)'


class Downloader:
    def __init__(self):
        self.last_request = {}

    def get(self, endpoint, params, delay):
        host = urlsplit(endpoint).hostname
        time.sleep(max(0, self.last_request.get(host, 0) + delay - time.monotonic()))
        self.last_request[host] = time.monotonic()
        url = f'{endpoint}?{urlencode(params)}'
        config = f'url = {json.dumps(url)}\nuser-agent = {json.dumps(USER_AGENT)}\n'
        curl = 'curl.exe' if os.name == 'nt' else 'curl'
        try:
            response = subprocess.run(
                [curl, '-q', '--noproxy', '*', '--proto', '=https', '--silent', '--fail',
                 '--connect-timeout', '8', '--max-time', '22', '--retry', '2', '--retry-max-time', '45',
                 '--config', '-', '--write-out', '\n%{http_code}'],
                input=config.encode(), capture_output=True, timeout=72,
            )
        except (FileNotFoundError, subprocess.TimeoutExpired):
            raise RuntimeError(f'Could not complete a direct request to {host}.') from None
        body, _, status = response.stdout.rpartition(b'\n')
        if response.returncode or status != b'200':
            raise RuntimeError(f'{host} returned HTTP {status.decode(errors="replace") or "000"} '
                               f'(curl exit {response.returncode}).')
        return body


def score_hundredths(value):
    try:
        score = Decimal(str(value))
        return int(score * 100) if score.is_finite() and 0 < score <= 10 else None
    except InvalidOperation:
        return None


def parse_douban_page(document):
    soup = BeautifulSoup(document, 'html.parser')
    entries = []
    for item in soup.select('ol.grid_view li .item'):
        link = item.select_one('.hd a[href]')
        title_parts = [part.get_text(' ', strip=True).strip(' /') for part in item.select('.hd .title')]
        rating = item.select_one('.rating_num')
        overview = item.select_one('.bd p')
        details = overview.get_text('\n', strip=True) if overview else ''
        year = re.search(r'(?:^|\n)\s*((?:18|19|20)\d\d)\s*/', details)
        rating_spans = rating.parent.select('span') if rating else []
        vote_line = next((node.get_text(strip=True) for node in rating_spans
                          if re.fullmatch(r'[\d,]+\s*人评价', node.get_text(strip=True))), '')
        subject = re.fullmatch(r'https://movie\.douban\.com/subject/(\d+)/', link['href']) if link else None
        score = score_hundredths(rating.get_text(strip=True)) if rating else None
        if not subject or not title_parts or not title_parts[0] or not score or not vote_line:
            raise RuntimeError('A Douban Top 250 entry could not be parsed.')
        other = item.select_one('.hd .other')
        aliases = title_parts[1:] + (other.get_text(' ', strip=True).split('/') if other else [])
        entries.append({'douban_id': subject[1], 'title': title_parts[0],
                        'aliases': [name.strip() for name in aliases if name.strip()],
                        'year': year[1] if year else '', 'douban_score': score,
                        'douban_votes': int(re.sub(r'\D', '', vote_line))})
    return entries


def douban_candidates(client):
    candidates = []
    for offset in range(0, CANDIDATE_LIMIT, 25):
        page = parse_douban_page(client.get(DOUBAN, {'start': offset}, delay=5))
        if len(page) != 25:
            raise RuntimeError(f'Douban offset {offset} returned {len(page)} of 25 entries.')
        candidates.extend(page)
    if len({row['douban_id'] for row in candidates}) != CANDIDATE_LIMIT:
        raise RuntimeError('The Douban pages overlapped. Keeping the previous published snapshot.')
    return candidates


def imdb_mapping(client, candidates):
    requested = [row['douban_id'] for row in candidates]
    mapping = defaultdict(set)
    for offset in range(0, len(requested), 50):
        values = ' '.join(json.dumps(value) for value in requested[offset:offset + 50])
        # Wikidata P4529 is the Douban film ID and P345 is the IMDb title ID.
        sparql = ('SELECT ?douban ?imdb WHERE { VALUES ?douban { ' + values
                  + ' } ?film wdt:P4529 ?douban; wdt:P345 ?imdb. }')
        result = json.loads(client.get(WIKIDATA, {'query': sparql, 'format': 'json'}, delay=1))
        for binding in result['results']['bindings']:
            douban, imdb = binding['douban']['value'], binding['imdb']['value']
            if re.fullmatch(r'tt\d{7,12}', imdb):
                mapping[douban].add(imdb)
    single = {douban: next(iter(ids)) for douban, ids in mapping.items() if len(ids) == 1}
    occurrences = Counter(single.values())
    return {douban: imdb for douban, imdb in single.items() if occurrences[imdb] == 1}


def release_date(value, year):
    try:
        parsed = datetime.strptime(value, '%d %b %Y').date()
    except (TypeError, ValueError):
        return year
    return parsed.isoformat() if not year or abs(parsed.year - int(year)) <= 1 else year


def combine(douban, imdb_id, details):
    if details.get('Response') != 'True':
        if details.get('Error', '').casefold() == 'movie not found!':
            return None
        raise RuntimeError('OMDb rejected the request. Check that the API key is activated and has quota.')
    if details.get('imdbID') != imdb_id or details.get('Type') != 'movie':
        return None
    score = score_hundredths(details.get('imdbRating'))
    votes = details.get('imdbVotes', '').replace(',', '')
    if score is None or not votes.isdecimal() or int(votes) == 0:
        return None
    year = douban['year']
    year_match = re.match(r'^\d{4}', details.get('Year', ''))
    if year and year_match and abs(int(year) - int(year_match[0])) > 1:
        return None
    aliases = sorted(set(douban['aliases'] + ([details['Title']] if details.get('Title') else [])))
    return {**douban, 'aliases': [alias for alias in aliases if alias != douban['title']],
            'imdb_id': imdb_id, 'imdb_score': score, 'imdb_votes': int(votes),
            'date': release_date(details.get('Released'), year or (year_match[0] if year_match else ''))}


def update(key):
    client = Downloader()
    candidates = douban_candidates(client)
    mapping = imdb_mapping(client, candidates)
    print(f'Douban candidates: {len(candidates)}. Unambiguous IMDb IDs: {len(mapping)}.', flush=True)
    if not mapping:
        raise RuntimeError('No unambiguous cross-site film IDs were found.')
    entries = []
    matches = [(row, mapping[row['douban_id']]) for row in candidates if row['douban_id'] in mapping]
    for index, (row, imdb_id) in enumerate(matches, start=1):
        details = json.loads(client.get(OMDB, {'apikey': key, 'i': imdb_id}, delay=0.35))
        entry = combine(row, imdb_id, details)
        if entry:
            entries.append(entry)
        if index % 50 == 0:
            print(f'Checked {index}/{len(matches)} IMDb IDs.', flush=True)
    if not entries:
        raise RuntimeError('No film had valid ratings from both sites.')
    entries.sort(key=lambda row: (-(row['douban_score'] + row['imdb_score']), int(row['douban_id'])))
    data = {'generated_at': datetime.now(timezone.utc).isoformat(timespec='seconds'),
            'candidate_limit': CANDIDATE_LIMIT, 'douban_candidates': len(candidates),
            'mapped_candidates': len(mapping), 'entries': entries}
    target = ROOT / 'site' / 'data.json'
    pending = target.with_suffix('.tmp')
    pending.write_text(json.dumps(data, ensure_ascii=False, separators=(',', ':')) + '\n', encoding='utf-8')
    pending.replace(target)
    print(f'Published film dataset: {len(entries)} entries.', flush=True)


if __name__ == '__main__':
    key = os.environ.get('OMDB_API_KEY', '').strip()
    if not re.fullmatch(r'[A-Za-z0-9_-]+', key):
        raise SystemExit('Set OMDB_API_KEY to the activated API key.')
    try:
        update(key)
    except (RuntimeError, ValueError, KeyError, TypeError) as error:
        raise SystemExit(f'Film ranking update failed: {error}') from None
