"""
Management command: scrape_bhartis
Usage: python manage.py scrape_bhartis
Cron (daily 11 PM): 0 23 * * * /path/to/venv/bin/python /path/to/manage.py scrape_bhartis
"""
import logging
import re
from datetime import datetime

from django.core.management.base import BaseCommand
from django.utils import timezone

from bharti.models import Bharti

try:
    import requests
    from bs4 import BeautifulSoup
    SCRAPING_AVAILABLE = True
except ImportError:
    SCRAPING_AVAILABLE = False

logger = logging.getLogger('bharti')

# Filter keywords (Marathi + English)
ARMY_KEYWORDS = [
    'आर्मी', 'army', 'agniveer', 'अग्निवीर', 'सैन्य', 'sainya',
    'nda', 'territorial army', 'indian army', 'capf', 'crpf', 'bsf',
    'cisf', 'itbp', 'ssb', 'military', 'defence', 'sainik'
]
POLICE_KEYWORDS = [
    'पोलीस', 'police', 'constable', 'srpf', 'महाराष्ट्र पोलीस',
    'maharashtra police', 'si ', 'sub inspector', 'psi', 'asst',
    'home guard', 'rakshak', 'रक्षक', 'शिपाई'
]
SCRAPE_URLS = [
    'https://majhinaukri.in/latest-jobs/',
    'https://majhinaukri.in/police-bharti/',
]

HEADERS = {
    'User-Agent': (
        'Mozilla/5.0 (Windows NT 10.0; Win64; x64) '
        'AppleWebKit/537.36 (KHTML, like Gecko) '
        'Chrome/120.0.0.0 Safari/537.36'
    )
}


def categorize(title: str) -> str:
    t = title.lower()
    if any(k.lower() in t for k in ARMY_KEYWORDS):
        return 'army'
    if any(k.lower() in t for k in POLICE_KEYWORDS):
        if 'maharashtra' in t or 'महाराष्ट्र' in t:
            return 'maha_police'
        return 'police'
    return 'general'


def parse_date(text: str):
    """Try to parse last date from text"""
    if not text:
        return None
    patterns = [
        r'(\d{2})[/-](\d{2})[/-](\d{4})',
        r'(\d{2})\s+(\w+)\s+(\d{4})',
    ]
    for pat in patterns:
        m = re.search(pat, text)
        if m:
            try:
                return datetime.strptime(m.group(), '%d/%m/%Y').date()
            except Exception:
                try:
                    return datetime.strptime(m.group(), '%d-%m-%Y').date()
                except Exception:
                    pass
    return None


def scrape_url(url: str) -> list:
    """Scrape a single URL and return list of job dicts"""
    jobs = []
    try:
        resp = requests.get(url, headers=HEADERS, timeout=20)
        resp.raise_for_status()
        soup = BeautifulSoup(resp.text, 'html.parser')

        # Try common article/post selectors
        articles = (
            soup.select('article.post') or
            soup.select('.entry-title') or
            soup.select('h2.post-title') or
            soup.select('.post-title') or
            soup.find_all('h2', class_=re.compile('title|post|entry', re.I))
        )

        # Fallback: find all links with job-like text
        if not articles:
            articles = soup.find_all('a', href=True)

        for item in articles:
            try:
                if item.name == 'a':
                    title = item.get_text(strip=True)
                    link = item['href']
                else:
                    a_tag = item.find('a')
                    if not a_tag:
                        continue
                    title = a_tag.get_text(strip=True)
                    link = a_tag.get('href', '')

                if not title or len(title) < 10:
                    continue

                # Filter by keywords
                title_lower = title.lower()
                is_relevant = (
                    any(k.lower() in title_lower for k in ARMY_KEYWORDS) or
                    any(k.lower() in title_lower for k in POLICE_KEYWORDS)
                )
                if not is_relevant:
                    continue

                # Make absolute URL
                if link.startswith('/'):
                    from urllib.parse import urlparse
                    parsed = urlparse(url)
                    link = f"{parsed.scheme}://{parsed.netloc}{link}"

                # Get description text nearby
                desc = ''
                parent = item.parent
                if parent:
                    desc = parent.get_text(strip=True)[:300]

                jobs.append({
                    'title': title[:500],
                    'url': link,
                    'short_desc': desc,
                    'category': categorize(title),
                    'last_date': parse_date(desc),
                })

            except Exception as e:
                logger.warning(f"Error parsing item: {e}")
                continue

    except requests.RequestException as e:
        logger.error(f"Network error scraping {url}: {e}")
    except Exception as e:
        logger.error(f"Unexpected error scraping {url}: {e}")

    return jobs


class Command(BaseCommand):
    help = 'Scrape latest Army/Police bharti notifications from majhinaukri.in'

    def add_arguments(self, parser):
        parser.add_argument(
            '--dry-run',
            action='store_true',
            help='Print results without saving to database',
        )
        parser.add_argument(
            '--limit',
            type=int,
            default=50,
            help='Max jobs to save per run (default: 50)',
        )

    def handle(self, *args, **options):
        if not SCRAPING_AVAILABLE:
            self.stderr.write(self.style.ERROR(
                'requests and beautifulsoup4 not installed. '
                'Run: pip install requests beautifulsoup4'
            ))
            return

        self.stdout.write(self.style.SUCCESS('🔍 Scraping started...'))
        logger.info('scrape_bhartis command started')

        total_new = 0
        total_skipped = 0
        dry_run = options['dry_run']
        limit = options['limit']

        for url in SCRAPE_URLS:
            self.stdout.write(f'  Scraping: {url}')
            jobs = scrape_url(url)
            self.stdout.write(f'  Found {len(jobs)} relevant jobs')

            for job in jobs[:limit]:
                if dry_run:
                    self.stdout.write(
                        f"  [DRY RUN] {job['category'].upper()}: {job['title'][:60]}"
                    )
                    total_new += 1
                    continue

                obj, created = Bharti.objects.get_or_create(
                    url=job['url'],
                    defaults={
                        'title': job['title'],
                        'category': job['category'],
                        'short_desc': job['short_desc'],
                        'last_date': job['last_date'],
                        'is_active': True,
                    }
                )
                if created:
                    total_new += 1
                    logger.info(f"New bharti added: {obj.title[:60]}")
                else:
                    total_skipped += 1

        summary = (
            f'✅ Scraping complete! '
            f'New: {total_new} | Skipped (already exists): {total_skipped}'
        )
        self.stdout.write(self.style.SUCCESS(summary))
        logger.info(summary)
