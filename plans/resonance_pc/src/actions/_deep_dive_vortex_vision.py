"""Independent vortex vision, forked from healing; no OCR or game input."""
from functools import lru_cache
from pathlib import Path
import json
import math

import cv2
import numpy as np

from ._deep_dive_event_matching import find_selection_cards, score_option_text
from ._deep_dive_option_priority import choose_event_option
from ._deep_dive_template_paths import template_path

PLAN = Path(__file__).resolve().parents[2]
ROOT = PLAN / 'templates/deep_dive/deep_dive_vortex'


@lru_cache(None)
def template(name, color=False):
    im = cv2.imread(str(template_path(ROOT, name)), cv2.IMREAD_COLOR if color else cv2.IMREAD_GRAYSCALE)
    if im is None:
        raise FileNotFoundError(name)
    return im


@lru_cache(None)
def catalog():
    return json.loads((PLAN / 'data/deep_dive_vortex/catalog.json').read_text(encoding='utf8'))


def match(gray, name, box):
    x,y,x2,y2 = box
    ref = template(name)
    r = cv2.matchTemplate(gray[y:y2,x:x2], ref, cv2.TM_CCOEFF_NORMED)
    if not np.isfinite(r).all():
        return 0., None
    _, score, _, (px,py) = cv2.minMaxLoc(r)
    return float(score), [x+px+ref.shape[1]//2,y+py+ref.shape[0]//2]


def heading_present(gray):
    r = cv2.matchTemplate(gray[15:90,525:775], template('event_heading'),
                         cv2.TM_SQDIFF_NORMED, mask=template('event_heading_mask'))
    if not np.isfinite(r).all():
        return None
    return float(r.min()) < .04


def ending_emblem_present(gray):
    """Shared Deco_Title emblem moved with Group_Left by finish animation."""
    response=cv2.matchTemplate(gray[475:560,315:420],template('ending_shared_emblem'),
                              cv2.TM_SQDIFF_NORMED,mask=template('ending_shared_emblem_mask'))
    if not np.isfinite(response).all():
        return None
    return float(response.min()) < .02


def text_score(roi, name):
    return score_option_text(roi, template(name, True))


def event_options(bgr):
    """Compare full configured option sets, grouping numeric variants by behavior."""
    data = catalog()
    by_id = {o['id']:o for o in data['options']}
    variants = []
    cache = {}
    for event in data['events']:
        count = len(event['options'])
        starts = {2:[262,412],3:[187,337,487],4:[112,262,412,562]}.get(count)
        if starts is None:
            continue
        rows = []
        for index,oid in enumerate(event['options']):
            o = by_id[oid]; y = starts[index]
            scores = []
            for state in ('normal','disabled','selected'):
                key = (count,index,o['text_key'],state)
                if key not in cache:
                    cache[key] = text_score(bgr[y:y+89,710:1110],o['text_key']+'_'+state)
                measured = cache[key]
                if measured is not None:
                    value,point = measured
                    scores.append((value,state,[point[0]+710,point[1]+y]))
            if not scores:
                break
            scores.sort(reverse=True)
            value,state,point = scores[0]
            rows.append({**o,'state':state,'point':point,'score':value,
                         'state_margin':value-scores[1][0]})
        if len(rows)==count and min(r['score'] for r in rows)>=.76:
            variants.append({'rows':rows,'score':sum(r['score'] for r in rows)/count})
    if not variants:
        return []
    # Numeric variants can share recognition evidence when they imply the same choice.
    grouped = {}
    for v in variants:
        candidates = [(index, row) for index, row in enumerate(v['rows'])
                      if row['supported'] and not row.get('native_only')
                      and not row['blocked'] and row['state'] != 'disabled']
        preferred = choose_event_option(candidates)[0] if candidates else None
        signature = (preferred, tuple((r['group'],r['blocked'],r['supported'],r.get('native_only', False),
                                      r['priority'],r['state']) for r in v['rows']))
        if signature not in grouped or v['score']>grouped[signature]['score']:
            grouped[signature]=v
    ranked=sorted(grouped.values(),key=lambda v:-v['score'])
    if len(ranked)>1 and ranked[0]['score']-ranked[1]['score']<.012:
        return []
    rows=ranked[0]['rows']
    if any(r['state_margin']<.025 for r in rows):
        return []
    return rows


def cards(gray):
    return find_selection_cards(gray, template)


def detect_event_page(rgb, *, read_choices=True):
    bgr=cv2.cvtColor(rgb,cv2.COLOR_RGB2BGR);gray=cv2.cvtColor(rgb,cv2.COLOR_RGB2GRAY)
    confirm,point=match(gray,'selection_confirm',(500,600,810,675))
    if read_choices and confirm>=.85:
        candidates=cards(gray)
        title=max(match(gray,n,(520,8,800,85))[0] for n in
                  ('selection_dice_title','selection_push_title','selection_reward_title'))
        if candidates and title>=.85:
            return {'scene':'event_card_selection','cards':candidates,'click':point}
    exit_score,_=match(gray,'result_exit',(500,610,790,719))
    item_exit,_=match(gray,'result_exit_item',(500,600,790,675))
    item_title,_=match(gray,'result_items_title',(510,120,790,215))
    if exit_score>=.9 or item_exit>=.9 and item_title>=.85:
        # Exit text shared by obtained/lost/intensified results, but never a selection page.
        if confirm<.75:
            return {'scene':'event_result','click':[280,630]}
    heading=heading_present(gray)
    if heading is None:
        return {'scene':'uncertain_event','valid':False}
    if heading:
        if read_choices:
            options=event_options(bgr)
            if options:return {'scene':'event_options','event_options':options}
        # NPC and portal events use the same title decoration, in a different
        # position after finish1. No character/name/narrative template required.
        emblem=ending_emblem_present(gray)
        if emblem is None:
            return {'scene':'uncertain_event','valid':False}
        if emblem:
            return {'scene':'event_ending','click':[1124,633]}
        # Positive coarse centered-portal evidence, not just missing text templates.
        hsv=cv2.cvtColor(bgr,cv2.COLOR_BGR2HSV)
        red=((hsv[:,:,0]<12)|(hsv[:,:,0]>170))&(hsv[:,:,1]>150)&(hsv[:,:,2]>90)
        centered=float(red[100:470,850:1040].mean())
        left=float(red[100:470,70:230].mean())
        if centered>.12 and left<.08:
            return {'scene':'event_ending','click':[1124,633],
                    'layout_evidence':[centered,left]}
        return {'scene':'event_options_unknown'}
    return None


def board_visible(rgb):
    gray=cv2.cvtColor(rgb,cv2.COLOR_RGB2GRAY)
    return (match(gray,'board_turn',(100,100,290,200))[0]>=.85 and
            match(gray,'board_actions_heading',(1010,320,1270,390))[0]>=.85)
