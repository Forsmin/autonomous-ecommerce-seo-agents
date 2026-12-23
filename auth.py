from google_auth_oauthlib.flow import InstalledAppFlow
from googleapiclient.discovery import build

SCOPES = ['https://www.googleapis.com/auth/webmasters.readonly']

flow = InstalledAppFlow.from_client_secrets_file('client_secrets.json', SCOPES)
creds = flow.run_local_server(port=0, prompt='select_account')

with open('token.json', 'w') as token:
    token.write(creds.to_json())

service = build('searchconsole', 'v1', credentials=creds)
site_list = service.sites().list().execute()
print('اتصال موفقیت‌آمیز بود! سایت‌های شما:')
print(site_list)
