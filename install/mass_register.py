# usage: python mass_register.py MyWmsList.txt
# TLS certificate validation is always on. For an https deployment with a
# private CA, point the requests-standard REQUESTS_CA_BUNDLE environment
# variable at the CA bundle file before running this script.
import sys

import requests

host = "http://127.0.0.1:8000"
# generate a token on the web interface and insert it here
# example:e165337d7cb46cd625d4f23435962a344d5f1aa0
token = "40b3d6be68526524fc55deb183caa21714f5026a"

# register parameters
registering_for_organization = "04b91371-f756-479f-abc3-ccdd84da9af9"  # int
external_authentication = False  # bool
external_username = ""  # str
external_password = ""  # str
external_auth_type = ""  # str, http_digest or http_basic
quantity = 1

#  read wms file
with open(sys.argv[1]) as f:
    lines = [line.rstrip() for line in f]

# example
data = {
    'uri': 'http://www.komserv4gdi.service24.rlp.de/ows/wms/07334016_Leimersheim?VERSION=1.1.1&SERVICE=WMS&REQUEST=GetCapabilities',  # example
    'for-org': registering_for_organization,
    'ext-auth': external_authentication,
    'ext-username': external_username,
    'ext-password': external_password,
    'ext-auth-type': external_auth_type,
    'quantity': quantity,
}

# make register requests

for url in lines:
    data['uri'] = url
    r = requests.post(host+'/api/service/', data=data,
                      headers={'Authorization': 'Token '+token})
    print(r.status_code)
    if r.status_code >= 400:
        pass
        # print(r.text)
    #req = session.post(host+"/service/add", data={'REQUEST': 'GetCapabilities' ,'SERVICE': 'WMS','page': 2, 'is_form_update': False, 'ogc_request': 'GetCapabilities', 'ogc_service': 'wms','ogc_version': '1.1.1','registering_with_group': 1,'registering_for_other_organization': '','uri': url})
    print("registering: " + url)
