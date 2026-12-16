import requests
from bs4 import BeautifulSoup
from flask import Blueprint, render_template, request, flash, session, redirect, url_for
import urllib.parse
import urllib3
import re

urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)

philgeps_bp = Blueprint('philgeps', __name__, url_prefix='/philgeps')

BASE_URL = "https://notices.philgeps.gov.ph/GEPSNONPILOT/Tender/SplashOpportunitiesSearchUI.aspx?menuIndex=3"

HEADERS = {
    'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36',
    'Accept': 'text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,*/*;q=0.8',
    'Accept-Language': 'en-US,en;q=0.9',
    'Connection': 'keep-alive',
}


@philgeps_bp.before_request
def require_login():
    if 'user_id' not in session:
        return redirect(url_for('auth.login'))


def fetch_philgeps_category_fallback(keyword=""):
    fallback_url = "https://notices.philgeps.gov.ph/GEPSNONPILOT/Tender/SplashOpenOpportunitiesUI.aspx?ClickFrom=OpenOpp&menuIndex=3"
    try:
        fallback_session = requests.Session()
        fallback_session.headers.update(HEADERS)
        response = fallback_session.get(fallback_url, timeout=20, verify=False, allow_redirects=True)
        if response.status_code != 200:
            return []

        soup = BeautifulSoup(response.text, 'html.parser')
        category_table = soup.find('table', id='dgSearchCatResult')
        if not category_table:
            return []

        keyword_parts = [part.lower() for part in re.findall(r'[a-z0-9]+', keyword.lower())]
        results = []
        for row in category_table.find_all('tr', class_=lambda value: value and any(cls in value for cls in ('GridItem', 'GridAltItem'))):
            cols = row.find_all('td')
            if len(cols) < 3:
                continue

            category = cols[1].get_text(' ', strip=True)
            count = cols[2].get_text(' ', strip=True)
            if keyword_parts and not all(part in category.lower() for part in keyword_parts):
                continue

            count_number = re.search(r'\d+', count)
            if count_number:
                count_value = int(count_number.group())
                count_label = f"{count_value} open opportunity" if count_value == 1 else f"{count_value} open opportunities"
            else:
                count_label = "Open opportunities"

            results.append({
                'procuring_entity': 'PhilGEPS Open Opportunities',
                'title': f"{category} ({count_label})",
                'pre_bid_date': 'View category',
                'url': fallback_url,
            })
        return results
    except requests.RequestException as exc:
        print(f"[ERROR] PhilGEPS category fallback failed: {exc}")
        return []


def fetch_philgeps_aspnet_handshake(keyword=""):
    results = []
    keyword = keyword.strip()
    if not keyword:
        return results

    session_http = requests.Session()
    session_http.headers.update(HEADERS)
    direct_search_url = "https://notices.philgeps.gov.ph/GEPSNONPILOT/Tender/SplashOpportunitiesSearchUI.aspx?menuIndex=3"

    try:
        init_resp = session_http.get(direct_search_url, timeout=20, verify=False, allow_redirects=False)
        for _ in range(5):
            if init_resp.status_code not in (301, 302, 303, 307, 308):
                break
            location = init_resp.headers.get('Location', '')
            if not location:
                break
            if location.startswith('/'):
                location = urllib.parse.urljoin(direct_search_url, location)
            if 'ErrorPage/ErrorPage.aspx' in location:
                print('[ERROR] PhilGEPS returned its portal error page.')
                return fetch_philgeps_category_fallback(keyword)
            init_resp = session_http.get(location, timeout=20, verify=False, allow_redirects=False)
        if init_resp.status_code != 200:
            return results

        soup_init = BeautifulSoup(init_resp.text, 'html.parser')
        form = soup_init.find('form', id='OpportunitiesSearchUI') or soup_init.find('form', attrs={'name': 'OpportunitiesSearchUI'})
        if not form:
            return results

        payload = {}
        for field in form.find_all(['input', 'select']):
            name = field.get('name')
            if not name:
                continue
            payload[name] = field.get('value', '')

        payload['txtKeyword'] = keyword
        payload['btnSearch'] = 'Search'
        payload['txtHidden'] = 'False'

        search_resp = session_http.post(direct_search_url, data=payload, timeout=20, verify=False, allow_redirects=False)
        for _ in range(5):
            if search_resp.status_code not in (301, 302, 303, 307, 308):
                break
            location = search_resp.headers.get('Location', '')
            if not location:
                break
            if location.startswith('/'):
                location = urllib.parse.urljoin(direct_search_url, location)
            if 'ErrorPage/ErrorPage.aspx' in location:
                print('[ERROR] PhilGEPS returned its portal error page after search.')
                return fetch_philgeps_category_fallback(keyword)
            search_resp = session_http.get(location, timeout=20, verify=False, allow_redirects=False)
        if search_resp.status_code != 200:
            return results

        soup_results = BeautifulSoup(search_resp.text, 'html.parser')
        if soup_results.find(id='lblNoRecords'):
            return results

        result_table = soup_results.find('table', id='dgSearchResult')
        rows = result_table.find_all('tr', class_=lambda value: value and any(cls in value for cls in ('GridItem', 'GridAltItem'))) if result_table else []

        for row in rows:
            cols = row.find_all('td')
            if not cols:
                continue

            link_tag = row.find('a', href=True)
            col_texts = [col.get_text(' ', strip=True) for col in cols]

            raw_title = link_tag.get_text(' ', strip=True) if link_tag else ' '.join(col_texts)
            if not raw_title:
                continue

            href = link_tag.get('href', '') if link_tag else ''
            if href.startswith('http'):
                direct_link = href
            elif href and not href.startswith('javascript:'):
                direct_link = f"https://notices.philgeps.gov.ph/GEPSNONPILOT/Tender/{href.lstrip('/')}"
            else:
                direct_link = direct_search_url

            procuring_entity = 'N/A'
            entity_pattern = r'(PROVINCE OF|CITY OF|MUNICIPALITY OF|DEPARTMENT OF|BUREAU OF|OFFICE OF|UNIVERSITY|COLLEGE|HOSPITAL|DISTRICT)'
            for text in col_texts:
                match = re.search(r'(PROVINCE OF [A-Za-z0-9\s]+|CITY OF [A-Za-z0-9\s]+|MUNICIPALITY OF [A-Za-z0-9\s]+)', text, re.IGNORECASE)
                if match:
                    procuring_entity = match.group(1).strip()
                    break
                if re.search(entity_pattern, text, re.IGNORECASE):
                    procuring_entity = text
                    break

            dates = []
            for text in col_texts:
                dates.extend(re.findall(r'\b\d{1,2}/\d{1,2}/\d{4}(?:\s+\d{1,2}:\d{2}(?:\s*[AP]M)?)?\b', text, re.IGNORECASE))

            pre_bid_date = dates[-1] if dates else 'N/A'
            clean_title = re.sub(r'^\d{1,2}/\d{1,2}/\d{4}(?:\s+\d{1,2}:\d{2}(?:\s*[AP]M)?)?', '', raw_title).strip()
            clean_title = re.sub(r'\s*,\s*(PROVINCE|CITY|MUNICIPALITY) OF.*$', '', clean_title, flags=re.IGNORECASE).strip()

            if clean_title:
                results.append({
                    'procuring_entity': procuring_entity,
                    'title': clean_title,
                    'pre_bid_date': pre_bid_date,
                    'url': direct_link,
                })

    except Exception as exc:
        print(f"[ERROR] PhilGEPS search failed: {exc}")

    return results


@philgeps_bp.route('/', methods=['GET'])
@philgeps_bp.route('/search', methods=['GET'])
def search():
    keyword = request.args.get('keyword', '').strip() or request.args.get('q', '').strip()
    opportunities = []

    if keyword:
        opportunities = fetch_philgeps_aspnet_handshake(keyword)
        if opportunities:
            flash(f"Loaded {len(opportunities)} PhilGEPS opportunity records for '{keyword}'.", "success")
        else:
            flash(f"PhilGEPS returned no opportunity matches for '{keyword}'. Try again later or use the Open Opportunities portal.", "warning")

    return render_template('philgeps/search.html', opportunities=opportunities, keyword=keyword)
