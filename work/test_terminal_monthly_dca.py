"""Synthetic prices and corporate actions only."""
import pandas as pd
import pytest

from terminal_monthly_dca import replay


def test_monthly_deposit_is_not_a_gain_and_split_dividend_remain_in_nav():
    days={}
    for date,price,split in [("2026-01-02",100,1),("2026-01-05",50,2),("2026-02-02",50,1)]:
        grid=pd.date_range(date+" 09:30",periods=2,freq="min",tz="America/New_York").tz_convert("UTC")
        days[date]={"split":split,"scale":1,"prices":(grid,[price,price],price)}
    actions={"TQQQ":{"2026-01-05":("2026-02-02",1.)}}
    a=replay(days,"TQQQ",actions)
    assert [o[:3] for o in a["orders"]]==[[0,"09:30",7],[2,"09:30",17]]
    assert a["flows"]==[800,0,800] and a["principal"]==[800,800,1600]
    assert [row[0] for row in a["daily"]]==pytest.approx([799,813,1612])
    assert a["daily"][1][4]==14 and a["daily"][-1][4]==0
    assert a["daily"][-1][0]-a["daily"][-2][0]-800==-1
    assert a["units"][-1]==pytest.approx(1612/(800+800/(813/800)))
