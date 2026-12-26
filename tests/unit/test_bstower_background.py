"""Run the production tower lease against an isolated Lua 5.3 session."""

import re
from pathlib import Path

import pytest


@pytest.fixture
def tower_lua():
    lua = pytest.importorskip("lupa.lua53").LuaRuntime(unpack_returned_tuples=True)
    host = Path(__file__).resolve().parents[2] / "plans/resonance_pc/bridge/host"
    source = "\n".join((host / name).read_text(encoding="utf8")
                       for name in ("bstower.hpp", "bstower_input.hpp"))
    parts = dict(re.findall(r'inline constexpr auto bstower_(\w+) = R"lua\((.*?)\)lua";', source, re.S))
    lua.globals().dispatch = lua.compile("".join(
        parts[key] for key in ("prelude", "input", "fields", "player", "estimates", "snapshot")
    ))
    lua.execute("""
        Json = {decode=function(v) return v end, encode=function(t) return t end}
        url = 'BSTower/UI/BSTower'
        UIManager = {GetCurrentPanelURL=function() return url end}
        CS = {UnityEngine={Time={unscaledDeltaTime=1/60}}}
        Sound = {}
        function Sound:play(cue, gain)
            if self.muted then return end
            if self.suspended then
                self.voices[#self.voices+1] = cue
            else
                self.played = self.played + 1
            end
            return cue, gain
        end
        function make_sound()
            return setmetatable({voices={}, played=0, suspended=true, muted=false}, {__index=Sound})
        end
        Session = {isForeground=function(s) return s.focus end}
        Session.__index = Session
        function Session:syncForeground()
            self.hadTowerFocus = self.focus
            self.sound.suspended = not self.focus
            if self.focus then
                self.sound.played = self.sound.played + #self.sound.voices
                self.sound.voices = {}
            end
            return self.focus
        end
        package.loaded['UIBSTower/Session'] = Session
        function new_session()
            local s = setmetatable({alive=true, params={activityId=86000462}, focus=false,
                                    hadTowerFocus=false, sound=make_sound()}, Session)
            package.loaded['UIBSTower/UIBSTowerLuaBehaviour'] = {{perupdate=function() return s end}}
            return s
        end
        s, tracking = new_session(), {}
        function send(command, who, time)
            return dispatch({button=command, commit=true, run_id=who or 'a',
                             issued_ms=time or 0}, tracking)
        end
        function renew(ms) assert(send('@renew', 'a', ms).status=='submitted') end
    """)
    return lua


def test_suspended_cues_do_not_build_a_queue_or_burst_on_refocus(tower_lua):
    tower_lua.execute("""
        local other = make_sound()
        renew()
        s.sound:play('before-first-tick')
        local installed = s.sound.play
        for i=1,10000 do
            if i%60==0 then renew(i*16) end
            assert(s:syncForeground())
            s.sound:play('step', 0.8)
        end
        assert(tracking.lease.skipped==10001 and s.sound.play==installed)
        assert(#s.sound.voices==0 and not s.sound.muted)
        other:play('unrelated')
        assert(#other.voices==1 and other.play==Sound.play)
        s.focus=true
        assert(s:syncForeground() and s.sound.played==0 and rawget(s.sound,'play')==nil)
        local cue, gain=s.sound:play('swing', 0.75)
        assert(cue=='swing' and gain==0.75 and s.sound.played==1)
        s.focus=false
        assert(s:syncForeground())
        s.sound:play('step')
        assert(#s.sound.voices==0 and s.sound.played==1)
    """)


@pytest.mark.parametrize("finish", [
    "send('@release')", "s:syncForeground(false)", "s.leaving=true; s:syncForeground()",
    "CS.UnityEngine.Time.unscaledDeltaTime=4; s:syncForeground()", "url='other'; s:syncForeground()",
    "s.params.activityId=0; s:syncForeground()",
    "s.params.activityId=0; assert(send('@renew').reason=='wrong_activity')",
])
def test_background_effect_hook_lifetime(tower_lua, finish):
    tower_lua.execute("""
        s.sound.muted = true
        custom = function() return 'custom' end
        s.sound.play = custom
        renew()
        assert(send('@renew', 'b').status=='waiting')
        send('@release', 'b')
        assert(s.sound.play~=custom)
    """)
    tower_lua.execute(finish)
    tower_lua.execute("""
        assert(s.sound.play==custom and s.sound.muted)
        assert(tracking.lease==nil and rawget(s, 'syncForeground')==nil)
    """)


def test_replacement_audio_and_session_do_not_share_hooks(tower_lua):
    tower_lua.execute("""
        local first=s.sound
        renew()
        s.sound=make_sound()
        assert(s:syncForeground() and first.play==Sound.play and s.sound.play~=Sound.play)
        local second=s
        s=new_session()
        renew()
        assert(second.sound.play==Sound.play and second.syncForeground==Session.syncForeground)
        local wrapped=s.sound.play
        local sync=s.syncForeground
        local newer=function(...) return wrapped(...) end
        s.sound.play=newer
        s.syncForeground=function(...) return sync(...) end
        send('@release')
        assert(s.sound.play==newer)
        assert(not s:syncForeground() and s.sound:play('original')=='original')
        assert(#s.sound.voices==1)
        s.params.activityId=0
        assert(send('@renew').reason=='wrong_activity' and tracking.lease==nil)
    """)
