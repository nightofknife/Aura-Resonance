from plans.resonance_pc.src.actions import _deep_dive_node_rewards as rewards
from plans.resonance_pc.src.actions import consciousness_deep_dive_single_run_pc_actions as runtime


def result(value=50):
    return {'scene':'event_result','valid':True,'click':[280,630],'result_visual':[value]*576}


def stable(s,o,t):
    rewards.step(s,o,t)
    return rewards.step(s,o,t+.4)


def test_passive_reward_drained_before_original_phase_resumes():
    phase = 'rotate_ready'
    s={'phase':phase,'phase_started':0}
    assert stable(s,result(),10)==('node_reward_dismiss',[280,630])
    assert s['phase']==phase
    assert rewards.step(s,result(),10.5)==('wait',None)
    assert stable(s,result(130),12)[0]=='node_reward_dismiss'
    assert s['node_reward']['attempts']==1
    board={'scene':'board','valid':True}
    assert rewards.step(s,board,14)==('wait',None)
    assert rewards.step(s,board,14.4) is None
    assert s['phase']==phase


def test_same_popup_retries_bounded():
    s={'phase':'shop_return'}
    assert stable(s,result(),10)[0]=='node_reward_dismiss'
    assert stable(s,result(),13)[0]=='node_reward_dismiss'
    assert stable(s,result(),16)[0]=='node_reward_dismiss'
    assert stable(s,result(),19)[0]=='event_blocked'


def test_settlement_preempts_extra_rewards():
    s={'phase':'shop_return','status':'running','node_reward':{'pending':'dismiss'}}
    assert runtime._advance_state(s,{'scene':'settlement'})[0]=='settlement'


def test_inspiration_then_formation_runs_battle_start(monkeypatch):
    clock=[100.];monkeypatch.setattr(runtime.time,'time',lambda:clock[0])
    s={'phase':'battle_prepare','phase_started':99,'pending_move':{'event':'elite_battle'},
       'move_history':[],'events':[],'turns_completed':0}
    assert runtime._advance_state(s,result())==('wait',None)
    clock[0]+=.4
    assert runtime._advance_state(s,result())[0]=='node_reward_dismiss'
    formation={'valid':True,'scene':'battle_formation','click':[1100,620]}
    clock[0]+=3
    assert runtime._advance_state(s,formation)==('wait',None)
    assert runtime._advance_state(s,formation)==('wait',None)
    assert runtime._advance_state(s,formation)[0]=='click_battle_start'
    assert s['phase']=='battle_wait' and not s['move_history']


def test_arbitrary_reward_sequence_has_no_page_count_or_total_time_limit():
    s={'phase':'battle_prepare','pending_move':{'event':'elite_battle'}}
    for i in range(40):
        # 400 seconds in total, with steady progress; no three-page/90s cap.
        assert stable(s,result(30 if i%2 else 180),10+i*10)[0]=='node_reward_dismiss'
        assert s['phase']=='battle_prepare'
    assert s['node_reward_clicks']==40
    assert rewards.step(s,{'scene':'battle_formation'},411)==('wait',None)
    assert 'node_reward' not in s


def test_identical_rewards_separated_by_transition_reset_per_page_attempts():
    s={'phase':'shop_wait'}
    for i in range(8):
        assert stable(s,result(),10+i*4)[0]=='node_reward_dismiss'
        assert rewards.step(s,{'scene':'unknown'},11+i*4)==('wait',None)
    assert s['node_reward_clicks']==8
