"""Embedded bitmap font for the front Star TSP100III.

That printer is raster-only (STAR Graphic Mode): it ignores text
commands and prints only pictures. Glyphs for ASCII 32-126 rendered
from DejaVu Sans Mono (regular + bold), 13x28 dot cells, 2 bytes per
row, zlib-compressed and base64-encoded. Stdlib only, no PIL needed
on the Pi.
"""

FONT_CELL_W = 13
FONT_CELL_H = 28
FONT_ROW_BYTES = 2

FONT_B64 = (
    "eNqtWM1u20YQHkmB5AKKyKIXOXBNxkUPvW2SQ5jADRUU8HOsIENGgQRg0YsLFOU+Uh5hDkFOfYh9"
    "BB59U7/ZFfXjkEs67n4wRNm7nP/5Zk30+DVuwP737evU7PEgeXqsnyymi/KuvDvhOU5v7MZ+T6+A"
    "n1pPDYHIJPx28ZJe0ltKaMJDLbjQuU3M0O1oWhld0xV9wc81ZTaiv+xIDWPBSA1su56QZjKKaU5n"
    "dEnreBW//7SstC1sXiWqnz/7r4EZ0AgW1CenDvW3If42wJ6vz51sd8mO+xhu33TS6tGL9BlHFNEz"
    "vkjb/Be2sazK6lvs3a+Jw5ieQNM+KzKReUy+e3mBpYmJEQ/jvVhHYw4oQLfpRQlnrLTShV4DGp/y"
    "LeMEPg7Yg1z+oSF6I0psEsjPhHJOmWyt78jpKTrmNu8+p+Wc86V/1tqWnIQylEfAmKeMquWYFWuW"
    "6It0oHXlnLNynsvx/NxrrMk+57C8Cao9W/iTN6bkW7v1p4U/AxlQ2tLS4usYzlwUQ3mVc2a3EYNs"
    "hWeJYWbzoLwIVikufLzh+Uh7+wacm+Qb8rEzP4PnOutIUTXhcyqAc/RQqkj1rx0X74PP7rWg21pO"
    "NYLcW/ymq75zjl1WI+MewEfwAM+1QgBX1VXxWf0bCz6rq2JVpTDyTLRo8WNET813YKI5Mlux1I+W"
    "hXcF8hp6KpcviDpvn5UqFPgoNyEtI3uWZi6vCwd5yugsjewkUEcllWbJ2mu2X3bJpSkDXhFrfBWp"
    "o+euPtF+TgVTZsKJzVKxTcpgaZfWd8JMJ3YS8MuhUVLDx2aG9Rw3TjFh+yKOmBrw3pQmD9FDgRjw"
    "0qxoTf8Af9LKLI2WyBShfFGtyKs8UE1FUVRFdfvpd+CjugHWLuk8Auf0LfC3/qCvHR+tgKVGNByC"
    "c4/rg8WB94sefRf1YFEDhYOVGuiXL63yhDfNQGKyaKkHLsAJDlID5g8u2H2DAh3yFsLjCnNdYgae"
    "j3SKKk4C9m2qTdWcZ+G+tNXwAKoXj7lNfi/YVjrTqXkKRB384FqYWiBLJFc+poD9xWYOikPyxOdz"
    "hgRT98S5m2jCee213J50DNTPLy7rd7PLaDdlhethYiamPQoC2dE81kkeyhRXT9Z+NpApwVW+bmb3"
    "qHE220N2NPNKRD/Cg+Ie+p/X5m5zd/h97iwaPuqdkeMzQpfO/eRjc32uu7vZ693cVOd1zq97TOiH"
    "PNiD/3SNmZY+U2z5AR0H+s50H/tQ99DPcYtITBMbtcob2JHds8hD6r1eoif8stMz83rquPE+0O5P"
    "j9C92K9zYHiEEP9J5tb3gaQls9+hPwZYDH3phXmFXTm9MS+k6aCFtMl7B7RWLHzd7c8PiNtNulbH"
    "6D73MH8281If/muT5+uhBw+i8u7Jq+8SmgL6Tm1UzeIpHaOnfQvpiP4OiLm3wz7/ZqmfQ0l943c/"
    "ArBP96nbmgN3DNjzfiQ8uGXB9Gf9q35jhaN66cmn4LI9B6rg/HnIn0o7pnY8Pdly4QxVlHXM554D"
    "h7i7nSAeobp1t/CD2rkEDmsJdYt7U7//8vWZZC6P6lbefix/3NglGuo/LqvfWq36D3fobIA="
)

FONT_BOLD_B64 = (
    "eNqtV81u4zYQpiPAuqRWjg1gR97LnpXNodJGibzoi6gIUJ/alRFg46BOxEfaR+Cpp2KfYYq+AI+5"
    "pd+QVizZEiV3yw+JLYOjGc7fNxTi+5e/hzGw+717xWqHY/SN83E+yU+pfClfpupcnctXeqUreSWu"
    "xH2n1AkQyFB9XHwQH8WtCGWgPDoBPlCmQnlidrTaKTbiV/En/jZRQr6I6ZP2Iu/Mi0ZaULedAXTE"
    "kJ4Ct+IhWkb/fP1br/SKMh0Ww/w5fI2kJ72t/ycNjM2vnvDkSB7KTcVpY88b3t51ij2tcQDezzMK"
    "ZCAzej+v4n5s3pS61Mefd/8tE2Np/woV4/uz3bFyQAk1gr/hUeMn68UfkQ2R6Ao9Z2eiYorpCz3g"
    "rwD4KYG9gXTlWSZ+OqhCRqYz7fCEKNVKIYOBkfKULwNxAStjUVLpyOtQZuqSZUzkR9s3CPqFStRR"
    "t5zHOlSgflAznPMSujnyI2XRLZepTEWCkeH7O2roc0VKhZTm7PEHWdKakcc5e9TtT3N6YptgMSph"
    "l1/TjkrYxS+mCIjhB/u9yDmGWV/84I+CLBLKKDTnu1SZDI/OyOGV1CYX9NdRJLSvQ7lBHm+QC74W"
    "Gr8NXBzx+mf/Woi1eEbVetDj6UA943nhlEA3UpHJT85py0fjbb9ydyhfhhTnRXT3dam/FX9FFt+K"
    "pb7ThUjnofapLX5cB4GcyRnYiCs4AxBLLHL0+RJZWUW9VKWyElgaGahceR3QdJ6KuIFUTOcB+Q65"
    "kuvd6tOVJn5asXaHV/g0lZb6d/v0X+QY/XUbI8MKAb6EtTGQFvC/43wF7cA1XDTgttNv75/O8wXo"
    "ZaMDfFJ3qnTWLafFSt0rdCVhIP9AL1xt4+KYlzrh7vNrvdaP+gn4XHwulkBeg0MuZ2yA5/wLcM9A"
    "tqx6/Gl4DF2vmWfgsZ6+m2GKQHfWHGv85yqSQ/LFrc/w06Kj/qp6sDUg7xGHYlu5zv7C2pCb8Dw6"
    "k7/lo6KH/+pzziGc+XK4dD+vFLYBmRkiRl86B+/OYKHtVt1yZEkM8yqAjPmNc4ceKTFvcud1TDdm"
    "WgmYS2Q10bBHu+U4aOutJFs31C+GQzR3eTu78PSSAmsnu3DVToQLvKP1fKC5GDNcNTGPeV4WPOXx"
    "tIcMyNunrNDs6wbvaOdn+E/esP8K8T+v15fXl/ozn2py5PzeMhfSHHUQonLXiPkjPi+ov5tdQy6t"
    "6h6Vn0LuesCEbnhiXmPAeejiv7e58QLvf6wxg9vO5lxhc5nzC9XPd59OfR75tGORY+q9WmxnUrMz"
    "sXbSO3NfdfrT3CKa6J8BMV3v2dhdR9Ut0cY9lF4LII/JzcFiOlGwlfXKa5mYHh53Zvoz0FGvwidv"
    "QPx+x0zwYPivjn65Y/zZni+2E/f16zd9qqUeZD8PduR1hc41o1BfnE1FEwPPt7AcCP+j9jMn/4lt"
    "vHg224sg+QP8uR+BZGDdWt/zPdowoOW/AeezPMgcuCye8ie6MQzYL7fGPsOztoMr08H1MXbOLIea"
    "N/DN8xk3Lff8Wt11Jub+7ppbd32puvHdAkG97luraTwYzZXuvx0WeNTUnw6Ixu1ZqX/uPNW/Jng3"
    "Uw=="
)
