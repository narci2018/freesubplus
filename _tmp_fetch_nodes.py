import sys, io, urllib3
sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding='utf-8', errors='replace')
urllib3.disable_warnings()
import requests
pr = {'http': 'http://127.0.0.1:10808', 'https': 'http://127.0.0.1:10808'}
for url in ('https://www.vpngate.net/api/iphone/', 'http://www.vpngate.net/api/iphone/'):
    try:
        r = requests.get(url, timeout=30, verify=False, proxies=pr)
        print(url, r.status_code, len(r.content), repr(r.text[:200]))
        if len(r.content) > 10000:
            open(r'C:\Tools2\freesub\_tmp_vpngate.csv', 'wb').write(r.content)
            print('SAVED')
            break
    except Exception as e:
        print(url, 'ERR', repr(e))
