"""Offline demo; run python pricing.py. All yields in percentage points, spreads in BP."""
import csv, json, math
from pathlib import Path
from datetime import date
ROOT=Path(__file__).resolve().parent

def run(target, rows):
    cutoff=date.fromisoformat(target['as_of'])
    selected=[]; excluded=[]
    for r in rows:
        reason=[]
        age=(cutoff-date.fromisoformat(r['issue_date'])).days
        if not 0<age<=90: reason.append('非发行日前90天样本')
        for k in ('industry','rating','structure'):
            if r[k]!=target[k]: reason.append(k+'不匹配')
        if float(r['term_years'])!=target['term_years']: reason.append('期限不匹配')
        if reason: excluded.append({'bond':r['bond'],'reason':reason}); continue
        try:
            s=(float(r['issue_yield_pct'])-float(r['benchmark_pct']))*100
            w=float(r['weight'])
            if not math.isfinite(s) or not math.isfinite(w) or w<=0: raise ValueError()
        except (ValueError,TypeError): raise ValueError('有效样本缺少可靠利率或权重：'+r['bond'])
        selected.append({'bond':r['bond'],'spread_bp':round(s,8),'weight':w})
    if len(selected)<3: raise ValueError('可比样本不足3只，转人工研究')
    total=sum(x['weight'] for x in selected)
    avg=sum(x['spread_bp']*x['weight'] for x in selected)/total
    fair=target['benchmark_pct']+(avg+sum(target[k] for k in ('credit_adjustment_bp','market_adjustment_bp','terms_adjustment_bp')))/100
    half=target['scenario_halfwidth_bp']/100
    if half<0 or target['book_low_pct']>target['book_high_pct']: raise ValueError('估值宽度或簿记区间无效')
    cash=target['cash']+target['operating_cash_before_interest']-target['capex']+target['available_credit']
    due=target['principal_due']+target['interest_due']
    if due<=0: raise ValueError('本息需求须大于0')
    q=target['quote_pct']
    acceptable=q>=fair-1e-9 and target['book_low_pct']<=q<=target['book_high_pct']
    return {'data_type':target['data_type'],'selected':selected,'excluded':excluded,'weighted_spread_bp':round(avg,2),'fair_yield_pct':round(fair,4),'scenario_range_pct':[round(fair-half,4),round(fair+half,4)],'quote_gap_bp':round((q-fair)*100,2),'cash_available':round(cash,2),'debt_service_due':round(due,2),'coverage':round(cash/due,4),'cash_surplus':round(cash-due,2),'price_test_pass':acceptable,'status':'待人工审批；不可自动申购' if not target['credit_approved'] or not acceptable else '收益及示例准入检查通过，仍待正式人工审批'}

if __name__=='__main__':
    target=json.loads((ROOT/'target.json').read_text(encoding='utf-8'))
    rows=list(csv.DictReader((ROOT/'comparables.csv').open(encoding='utf-8')))
    result=run(target,rows)
    assert result['fair_yield_pct']==2.28 and result['weighted_spread_bp']==50 and result['quote_gap_bp']==7
    assert result['coverage']==1.0465 and len(result['selected'])==3
    print(json.dumps(result,ensure_ascii=False,indent=2))
