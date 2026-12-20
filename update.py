"""Refresh the public Douban and IMDb film ranking (Top 250 + latest & hot films)."""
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
DOUBAN_REXXAR = 'https://m.douban.com/rexxar/api/v2/subject_collection/{name}/items'
DOUBAN_DETAIL = 'https://m.douban.com/rexxar/api/v2/movie/{douban_id}'
DOUBAN_TOP250_HTML = 'https://movie.douban.com/top250'
WIKIDATA = 'https://query.wikidata.org/sparql'
OMDB = 'https://www.omdbapi.com/'

BROWSER_UA = (
    'Mozilla/5.0 (Windows NT 10.0; Win64; x64) '
    'AppleWebKit/537.36 (KHTML, like Gecko) '
    'Chrome/131.0.0.0 Safari/537.36'
)
BOT_UA = 'genlier/movie-scoreboard (https://github.com/genlier/movie-scoreboard)'

# Priority order: classic Top 250 first, then currently showing & latest releases, then recent hot films.
DOUBAN_COLLECTIONS = (
    ('movie_top250', 250, True),
    ('movie_showing', 50, False),
    ('movie_weekly_best', 50, False),
    ('movie_real_time_hotest', 50, False),
    ('movie_latest', 350, False),
    ('movie_hot_gaia', 300, False),
)

MAX_OMDB_REQUESTS = 850
MAX_DETAIL_LOOKUPS = 400


class OmdbQuotaError(RuntimeError):
    """Raised when the daily OMDb API quota is exhausted."""


class Downloader:
    def __init__(self):
        self.last_request = {}

    def get(self, endpoint, params=None, delay=0.5, *, headers=None, user_agent=BOT_UA, timeout=22, allow_status=()):
        host = urlsplit(endpoint).hostname
        time.sleep(max(0, self.last_request.get(host, 0) + delay - time.monotonic()))
        self.last_request[host] = time.monotonic()
        url = f'{endpoint}?{urlencode(params)}' if params else endpoint
        lines = [f'url = {json.dumps(url)}', f'user-agent = {json.dumps(user_agent)}']
        for name, value in (headers or {}).items():
            lines.append(f'header = {json.dumps(f"{name}: {value}")}')
        config = '\n'.join(lines) + '\n'
        curl = 'curl.exe' if os.name == 'nt' else 'curl'
        try:
            response = subprocess.run(
                [curl, '-q', '-4', '--http1.1', '--noproxy', '*', '--proto', '=https',
                 '--silent', '--show-error',
                 '--connect-timeout', '15', '--max-time', str(timeout),
                 '--retry', '3', '--retry-delay', '2', '--retry-all-errors', '--retry-max-time', '60',
                 '--config', '-', '--write-out', '\n%{http_code}'],
                input=config.encode(), capture_output=True, timeout=timeout * 3 + 30,
            )
        except (FileNotFoundError, subprocess.TimeoutExpired):
            raise RuntimeError(f'Could not complete a direct request to {host}.') from None
        body, _, status = response.stdout.rpartition(b'\n')
        status_str = status.decode(errors='replace') or '000'
        if response.returncode or (status_str != '200' and status_str not in allow_status):
            detail = response.stderr.decode(errors='replace').strip().splitlines()
            reason = f' ({detail[-1]})' if detail else ''
            raise RuntimeError(
                f'{host} returned HTTP {status_str} '
                f'(curl exit {response.returncode}){reason}.'
            )
        return body


def score_hundredths(value):
    try:
        score = Decimal(str(value))
        return int(score * 100) if score.is_finite() and 0 < score <= 10 else None
    except InvalidOperation:
        return None


def parse_douban_html_page(document):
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
        entries.append({
            'douban_id': subject[1],
            'title': title_parts[0],
            'aliases': [name.strip() for name in aliases if name.strip()],
            'year': year[1] if year else '',
            'douban_score': score,
            'douban_votes': int(re.sub(r'\D', '', vote_line)),
            'source': 'movie_top250',
        })
    return entries


def parse_rexxar_item(item, source_name):
    douban_id = str(item.get('id') or '').strip()
    title = str(item.get('title') or '').strip()
    rating = item.get('rating') or {}
    score = score_hundredths(rating.get('value'))
    votes = rating.get('count')
    if not douban_id.isdecimal() or not title or score is None or not isinstance(votes, int) or votes <= 0:
        return None
    if item.get('type') and item.get('type') != 'movie':
        return None
    subtitle = str(item.get('card_subtitle') or '')
    year_match = re.search(r'\b((?:18|19|20)\d\d)\b', subtitle)
    year = str(item.get('year') or '') or (year_match.group(1) if year_match else '')
    if year and not re.fullmatch(r'(?:18|19|20)\d\d', year):
        year = ''
    return {
        'douban_id': douban_id,
        'title': title,
        'aliases': [],
        'year': year,
        'douban_score': score,
        'douban_votes': votes,
        'source': source_name,
    }


def fetch_rexxar_collection(client, name, limit):
    headers = {
        'Referer': 'https://m.douban.com/movie/',
        'Accept': 'application/json, text/plain, */*',
        'Accept-Language': 'zh-CN,zh;q=0.9,en;q=0.8',
    }
    rows = []
    start = 0
    total = None
    while start < limit and (total is None or start < total):
        count = min(50, limit - start)
        payload = json.loads(client.get(
            DOUBAN_REXXAR.format(name=name),
            {'start': start, 'count': count},
            delay=0.6,
            headers=headers,
            user_agent=BROWSER_UA,
        ))
        total = payload.get('total') or 0
        items = payload.get('subject_collection_items') or []
        if not items:
            break
        for item in items:
            parsed = parse_rexxar_item(item, name)
            if parsed:
                rows.append(parsed)
        start += len(items)
    return rows


def douban_candidates(client):
    by_id = {}
    ordered = []
    collection_stats = {}
    for name, limit, required in DOUBAN_COLLECTIONS:
        try:
            rows = fetch_rexxar_collection(client, name, limit)
        except RuntimeError as error:
            if name == 'movie_top250':
                print(f'Rexxar {name} failed ({error}); falling back to HTML Top 250.', flush=True)
                rows = []
                for offset in range(0, 250, 25):
                    page = parse_douban_html_page(client.get(
                        DOUBAN_TOP250_HTML, {'start': offset}, delay=2.0,
                        headers={'Accept': 'text/html', 'Accept-Language': 'zh-CN,zh;q=0.9'},
                        user_agent=BROWSER_UA,
                    ))
                    rows.extend(page)
            elif required:
                raise
            else:
                print(f'Skipping optional Douban collection {name}: {error}', flush=True)
                continue
        added = 0
        for row in rows:
            if row['douban_id'] not in by_id:
                by_id[row['douban_id']] = row
                ordered.append(row)
                added += 1
        collection_stats[name] = added
        print(f'Douban {name}: fetched {len(rows)} rated items ({added} new unique).', flush=True)
    if not ordered:
        raise RuntimeError('No rated Douban film candidates could be collected.')
    return ordered, collection_stats


def imdb_mapping_wikidata(client, douban_ids):
    mapping = defaultdict(set)
    for offset in range(0, len(douban_ids), 50):
        batch = douban_ids[offset:offset + 50]
        values = ' '.join(json.dumps(value) for value in batch)
        # Wikidata P4529 is the Douban film ID and P345 is the IMDb title ID.
        sparql = ('SELECT ?douban ?imdb WHERE { VALUES ?douban { ' + values
                  + ' } ?film wdt:P4529 ?douban; wdt:P345 ?imdb. }')
        try:
            result = json.loads(client.get(
                WIKIDATA, {'query': sparql, 'format': 'json'},
                delay=1.0, headers={'Accept': 'application/sparql-results+json'}, user_agent=BOT_UA, timeout=30,
            ))
        except RuntimeError as error:
            print(f'Wikidata batch {offset} failed ({error}); continuing with partial mapping.', flush=True)
            continue
        for binding in result['results']['bindings']:
            douban, imdb = binding['douban']['value'], binding['imdb']['value']
            if re.fullmatch(r'tt\d{7,12}', imdb):
                mapping[douban].add(imdb)
    single = {douban: next(iter(ids)) for douban, ids in mapping.items() if len(ids) == 1}
    occurrences = Counter(single.values())
    return {douban: imdb for douban, imdb in single.items() if occurrences[imdb] == 1}


def fetch_douban_detail(client, douban_id):
    headers = {
        'Referer': f'https://m.douban.com/movie/subject/{douban_id}/',
        'Accept': 'application/json, text/plain, */*',
        'Accept-Language': 'zh-CN,zh;q=0.9,en;q=0.8',
    }
    return json.loads(client.get(
        DOUBAN_DETAIL.format(douban_id=douban_id),
        delay=0.35,
        headers=headers,
        user_agent=BROWSER_UA,
    ))


def is_latin_title(text):
    if not text:
        return False
    # Exclude titles with CJK characters and ensure at least two ASCII letters.
    if re.search(r'[\u3040-\u30ff\u3400-\u9fff\uac00-\ud7af]', text):
        return False
    return len(re.findall(r'[A-Za-z]', text)) >= 2


def extract_title_queries(detail):
    candidates = []
    original = str(detail.get('original_title') or '').strip()
    if is_latin_title(original):
        candidates.append(original)
    for alias in detail.get('aka') or []:
        cleaned = re.sub(r'\s*[（(][^()（）]+[)）]\s*$', '', str(alias)).strip()
        if is_latin_title(cleaned) and cleaned not in candidates:
            candidates.append(cleaned)
    return candidates[:2]


def parse_pubdate(detail):
    for item in detail.get('pubdate') or []:
        match = re.match(r'^(\d{4}-\d{2}-\d{2})', str(item).strip())
        if match:
            return match.group(1)
    year = str(detail.get('year') or '').strip()
    return year if re.fullmatch(r'(?:18|19|20)\d\d', year) else ''


def release_date(value, fallback_date, year):
    try:
        parsed = datetime.strptime(value, '%d %b %Y').date()
    except (TypeError, ValueError):
        return fallback_date or year
    if not year or abs(parsed.year - int(year)) <= 1:
        return parsed.isoformat()
    return fallback_date or year


def combine(douban, expected_imdb_id, details):
    if details.get('Response') != 'True':
        error_msg = str(details.get('Error', '')).strip()
        lower = error_msg.casefold()
        if 'limit' in lower or 'quota' in lower:
            raise OmdbQuotaError(error_msg or 'OMDb daily request limit reached.')
        if lower == 'movie not found!' or 'incorrect imdb id' in lower:
            return None
        raise RuntimeError(f'OMDb rejected the request: {error_msg or "unknown error"}.')
    imdb_id = str(details.get('imdbID') or '').strip()
    if not re.fullmatch(r'tt\d{7,12}', imdb_id):
        return None
    if expected_imdb_id and imdb_id != expected_imdb_id:
        return None
    if details.get('Type') != 'movie':
        return None
    score = score_hundredths(details.get('imdbRating'))
    votes = str(details.get('imdbVotes', '')).replace(',', '')
    if score is None or not votes.isdecimal() or int(votes) == 0:
        return None
    year = douban.get('year') or ''
    year_match = re.match(r'^\d{4}', str(details.get('Year', '')))
    if year and year_match and abs(int(year) - int(year_match[0])) > 1:
        return None
    aliases = sorted(set(
        list(douban.get('aliases') or [])
        + ([details['Title']] if details.get('Title') else [])
    ))
    fallback_date = douban.get('fallback_date') or ''
    return {
        'douban_id': douban['douban_id'],
        'title': douban['title'],
        'aliases': [alias for alias in aliases if alias and alias != douban['title']],
        'year': year or (year_match[0] if year_match else ''),
        'douban_score': douban['douban_score'],
        'douban_votes': douban['douban_votes'],
        'imdb_id': imdb_id,
        'imdb_score': score,
        'imdb_votes': int(votes),
        'date': release_date(details.get('Released'), fallback_date, year or (year_match[0] if year_match else '')),
    }


def load_previous_snapshot(path_value):
    if not path_value:
        return {}
    snapshot_path = Path(path_value)
    if not snapshot_path.is_file():
        return {}
    try:
        data = json.loads(snapshot_path.read_text(encoding='utf-8'))
    except (OSError, json.JSONDecodeError):
        return {}
    previous = {}
    for entry in data.get('entries') or []:
        douban_id = str(entry.get('douban_id') or '')
        imdb_id = str(entry.get('imdb_id') or '')
        if douban_id.isdecimal() and re.fullmatch(r'tt\d{7,12}', imdb_id):
            previous[douban_id] = entry
    return previous


def omdb_query(client, key, params):
    raw = client.get(OMDB, {'apikey': key, **params}, delay=0.25, allow_status=('401', '403'))
    try:
        return json.loads(raw)
    except json.JSONDecodeError:
        raise RuntimeError(f'OMDb returned non-JSON response: {raw[:160].decode(errors="replace")}') from None


def verify_omdb_key(client, key):
    probe = omdb_query(client, key, {'i': 'tt0111161'})
    if probe.get('Response') == 'True' and probe.get('imdbID') == 'tt0111161':
        return
    error_msg = str(probe.get('Error') or 'Unknown OMDb error').strip()
    lower = error_msg.casefold()
    if 'limit' in lower or 'quota' in lower:
        raise RuntimeError(f'OMDb daily quota exhausted ({error_msg}). Try again tomorrow.')
    raise RuntimeError(
        f'OMDb API key verification failed ({error_msg}). '
        f'Check that you clicked the activation link in the OMDb email and stored only the key value in OMDB_API_KEY.'
    )


def update(key, previous_snapshot_path=''):
    client = Downloader()
    verify_omdb_key(client, key)
    print('OMDb API key verified.', flush=True)
    previous = load_previous_snapshot(previous_snapshot_path)
    if previous:
        print(f'Loaded {len(previous)} previously published films for incremental preservation.', flush=True)

    candidates, collection_stats = douban_candidates(client)
    candidate_ids = [row['douban_id'] for row in candidates]

    # Reuse verified IMDb IDs from previous snapshot first, then query Wikidata for the rest.
    known_mapping = {
        douban_id: previous[douban_id]['imdb_id']
        for douban_id in candidate_ids
        if douban_id in previous
    }
    unmapped_for_wikidata = [douban_id for douban_id in candidate_ids if douban_id not in known_mapping]
    wikidata_mapping = imdb_mapping_wikidata(client, unmapped_for_wikidata) if unmapped_for_wikidata else {}

    mapping = {**known_mapping, **wikidata_mapping}
    # Preserve aliases from previous snapshot when available.
    for row in candidates:
        old = previous.get(row['douban_id'])
        if old:
            row['aliases'] = sorted(set(row['aliases'] + list(old.get('aliases') or [])))
            if not row['year'] and old.get('year'):
                row['year'] = old['year']

    print(
        f'Douban unique candidates: {len(candidates)}. '
        f'Direct IMDb IDs (cache+Wikidata): {len(mapping)}.',
        flush=True,
    )

    entries_by_douban = {}
    omdb_calls = 0
    detail_calls = 0
    quota_exhausted = False

    # Phase 1: Query OMDb for all candidates with known IMDb IDs (highest precision).
    direct_matches = [row for row in candidates if row['douban_id'] in mapping]
    for index, row in enumerate(direct_matches, start=1):
        if omdb_calls >= MAX_OMDB_REQUESTS or quota_exhausted:
            break
        imdb_id = mapping[row['douban_id']]
        try:
            omdb_calls += 1
            details = omdb_query(client, key, {'i': imdb_id})
            entry = combine(row, imdb_id, details)
            if entry:
                entries_by_douban[row['douban_id']] = entry
        except OmdbQuotaError as error:
            print(f'OMDb quota reached during direct lookup: {error}', flush=True)
            quota_exhausted = True
            break
        except RuntimeError as error:
            print(f'OMDb lookup skipped for {imdb_id}: {error}', flush=True)
        if index % 100 == 0:
            print(f'Phase 1 (ID match): checked {index}/{len(direct_matches)}, collected {len(entries_by_douban)}.', flush=True)

    # Phase 2: For remaining candidates (especially brand-new 2025/2026 films missing Wikidata P4529),
    # fetch Douban original_title/aka and match via OMDb title + year.
    remaining = [row for row in candidates if row['douban_id'] not in mapping]
    print(f'Phase 2 (title+year match for latest/unmapped): {len(remaining)} candidates remaining, '
          f'OMDb budget left: {max(0, MAX_OMDB_REQUESTS - omdb_calls)}.', flush=True)

    for index, row in enumerate(remaining, start=1):
        if omdb_calls >= MAX_OMDB_REQUESTS or detail_calls >= MAX_DETAIL_LOOKUPS or quota_exhausted:
            break
        try:
            detail_calls += 1
            detail = fetch_douban_detail(client, row['douban_id'])
        except RuntimeError:
            continue
        title_queries = extract_title_queries(detail)
        aka_all = [str(a).strip() for a in (detail.get('aka') or []) if str(a).strip()]
        original = str(detail.get('original_title') or '').strip()
        if original:
            aka_all.insert(0, original)
        row['aliases'] = sorted(set(row['aliases'] + aka_all))
        row['fallback_date'] = parse_pubdate(detail)
        if not row['year'] and detail.get('year') and re.fullmatch(r'(?:18|19|20)\d\d', str(detail['year'])):
            row['year'] = str(detail['year'])

        for query_title in title_queries:
            if omdb_calls >= MAX_OMDB_REQUESTS or quota_exhausted:
                break
            params = {'apikey': key, 't': query_title, 'type': 'movie'}
            if row['year']:
                params['y'] = row['year']
            try:
                omdb_calls += 1
                details = omdb_query(client, key, params)
                entry = combine(row, None, details)
                if entry:
                    entries_by_douban[row['douban_id']] = entry
                    break
            except OmdbQuotaError as error:
                print(f'OMDb quota reached during title lookup: {error}', flush=True)
                quota_exhausted = True
                break
            except RuntimeError:
                continue
        if index % 50 == 0:
            print(f'Phase 2 progress: checked {index}/{len(remaining)}, OMDb calls {omdb_calls}, '
                  f'total collected {len(entries_by_douban)}.', flush=True)

    # Preserve previously published entries that were not refreshed in this run so the catalog grows over time.
    preserved_count = 0
    for douban_id, old_entry in previous.items():
        if douban_id not in entries_by_douban:
            entries_by_douban[douban_id] = old_entry
            preserved_count += 1

    # Enforce strict 1-to-1 IMDb ID uniqueness (prefer entries matched directly via Wikidata/cache).
    imdb_owners = defaultdict(list)
    for douban_id, entry in entries_by_douban.items():
        imdb_owners[entry['imdb_id']].append(douban_id)
    final_entries = []
    for imdb_id, owners in imdb_owners.items():
        if len(owners) == 1:
            final_entries.append(entries_by_douban[owners[0]])
        else:
            direct_owners = [d for d in owners if d in mapping]
            if len(direct_owners) == 1:
                final_entries.append(entries_by_douban[direct_owners[0]])

    if not final_entries:
        raise RuntimeError('No film had valid ratings from both sites.')

    final_entries.sort(key=lambda row: (-(row['douban_score'] + row['imdb_score']), int(row['douban_id'])))
    data = {
        'generated_at': datetime.now(timezone.utc).isoformat(timespec='seconds'),
        'candidate_limit': len(candidates),
        'douban_candidates': len(candidates),
        'mapped_candidates': len(final_entries),
        'preserved_entries': preserved_count,
        'collections': collection_stats,
        'entries': final_entries,
    }
    target = ROOT / 'site' / 'data.json'
    pending = target.with_suffix('.tmp')
    pending.write_text(json.dumps(data, ensure_ascii=False, separators=(',', ':')) + '\n', encoding='utf-8')
    pending.replace(target)
    print(
        f'Published film dataset: {len(final_entries)} entries '
        f'(OMDb calls: {omdb_calls}, preserved from previous: {preserved_count}).',
        flush=True,
    )


if __name__ == '__main__':
    key = os.environ.get('OMDB_API_KEY', '').strip()
    if not re.fullmatch(r'[A-Za-z0-9_-]+', key):
        raise SystemExit('Set OMDB_API_KEY to the activated API key.')
    prev_path = os.environ.get('PREVIOUS_SNAPSHOT', '').strip()
    try:
        update(key, prev_path)
    except (RuntimeError, ValueError, KeyError, TypeError) as error:
        raise SystemExit(f'Film ranking update failed: {error}') from None
