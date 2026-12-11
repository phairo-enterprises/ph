"""Synthetic bench. Compile entire production methods against simple input and drawing adapters."""

import ast
import collections
import pathlib
import sys
import time
from types import SimpleNamespace as NS
from unittest.mock import MagicMock

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[2]))
from openpilot.system.manager.process_health import driving_failures, missing_processes, TRAIL_SERVICES
from openpilot.world_trails.display import trail_fault_label, RoadLines

ROOT = pathlib.Path(__file__).resolve().parents[2] / 'openpilot'


def tested(path, owner, method, values):
  mod = ast.parse((ROOT / path).read_text(encoding="utf-8"))
  origin = next(n for n in mod.body if isinstance(n, ast.ClassDef) and n.name == owner) if owner else mod
  func = next(n for n in origin.body if isinstance(n, ast.FunctionDef) and n.name == method)
  code = compile(ast.Module(body=[func], type_ignores=[]), path, "exec")
  exec(code, values)
  return values[method]


class Events(set):
  def contains(self, name):
    return 'processNotRunning' in self


class Names:
  def __getattr__(self, key):
    return key


class Streams(dict):
  def __init__(self):
    super().__init__(
      managerState=NS(processes=[]),
      controlsState=NS(lateralControlState=NS(which=lambda: "normal", normal=NS(active=False))),
      deviceState=NS(chestnutPresent=False, thermalStatus=0, freeSpacePercent=88, memoryUsagePercent=20),
      peripheralState=NS(pandaType='unknown'),
      extrinsicsCalibration=NS(calStatus='calibrated'),
      driverMonitoringState=NS(
        lockout=False, alwaysOnLockout=False, activePolicy='vision', alertLevel='none', visionPolicyState=NS(uncertainOffroadAlertPercent=0)
      ),
      modelV2=NS(meta=NS(laneChangeState='none', hardBrakePredicted=False), frameDropPerc=0.0),
      modelDataV2SP=NS(laneTurnDirection='none'),
      longitudinalPlanSP=NS(events=[]),
      longitudinalPlan=NS(fcw=False),
      pandaStates=[],
      carControl=NS(),
      deviceMotion=NS(posenetOK=True, inputsOK=True),
      vehicleParameters=NS(valid=True),
    )
    self.updated = collections.defaultdict(bool)
    self.frame = 100
    self.recv_frame = collections.defaultdict(int, managerState=100)
    self.all_checks = lambda: True
    self.all_alive = lambda *_: True
    self.all_freq_ok = lambda *_: True


enums = Names()
base = {
  'missing_processes': missing_processes,
  'driving_failures': driving_failures,
  'EventName': enums,
  'ThermalStatus': NS(overheated=3),
  'AlertLevel': enums,
  'MonitoringPolicy': enums,
  'LaneChangeState': enums,
  'TurnDirection': enums,
  'log': NS(PandaState=NS(PandaType=enums), ExtrinsicsCalibration=NS(Status=enums)),
  'ET': enums,
  'DT_CTRL': 0.01,
  'time': time,
  'TESTING_CLOSET': False,
  'SIMULATION': False,
  'REPLAY': False,
  'CruiseHelper': MagicMock(),
  'cloudlog': MagicMock(),
  'car': NS(CarState=NS(GearShifter=enums)),
}
update = tested('selfdrive/selfdrived/selfdrived.py', 'SelfdriveD', 'update_events', base)
sm = Streams()
fixture = NS(
  params=NS(get_bool=lambda _: False, get=lambda _: None),
  events=Events(),
  events_sp=MagicMock(),
  big_model_loading=False,
  sm=sm,
  big_model_active=False,
  big_model_failed=False,
  enabled=True,
  startup_event=None,
  initialized=True,
  CP=NS(passive=False, pcmCruise=True, notCar=False, openpilotLongitudinalControl=False),
  dm_lockout_set=False,
  car_events=MagicMock(),
  car_events_sp=MagicMock(),
  CS_prev=NS(),
  is_ldw_enabled=False,
  calibrated_pose=None,
  excessive_actuation=False,
  not_running_prev=None,
  rk=NS(lagging=False),
  camera_packets=['cameras'],
  big_model_ready_t=0.0,
  sensor_packets=[],
  cruise_mismatch_counter=0,
  last_steering_pressed_frame=0,
  gps_location_service='gps',
  distance_traveled=0,
  mads=NS(enabled=False),
  icbm=MagicMock(),
  experimental_mode=False,
  is_metric=True,
)
fixture.events.add_from_msg = lambda msg: None
CS = NS(
  buttonEvents=[],
  canValid=True,
  canTimeout=False,
  gasPressed=False,
  regenBraking=False,
  brakePressed=False,
  cruiseState=NS(enabled=True),
  steeringPressed=False,
  aEgo=0.0,
  vEgo=0.0,
  gearShifter="park",
)


def check(dead, expected):
  sm["managerState"].processes = [NS(name=n, shouldBeRunning=True, running=False) for n in dead]
  update(fixture, CS)
  assert fixture.events == set(expected), (dead, fixture.events, expected)
  print('Production update_events', sorted(dead), '=>', sorted(fixture.events))


for name in sorted(TRAIL_SERVICES):
  check([name], [])
check(TRAIL_SERVICES, [])
for name in ('controlsd', 'dmonitoringd', 'dmonitoringmodeld', 'camerad', 'modeld', 'unknown'):
  check([name], ['processNotRunning'])
  check([*TRAIL_SERVICES, name], ['processNotRunning'])
sm.all_alive = lambda *_: False
check(TRAIL_SERVICES, ['cameraMalfunction'])
sm.all_alive = lambda *_: True
sm.all_freq_ok = lambda *_: False
check(TRAIL_SERVICES, ['cameraFrameRate'])
sm.all_freq_ok = lambda *_: True
sm["driverMonitoringState"].alertLevel = 'three'
check(TRAIL_SERVICES, ['driverDistracted3'])
check([*TRAIL_SERVICES, 'controlsd'], ['driverDistracted3', 'processNotRunning'])
sm["driverMonitoringState"].alertLevel = 'none'
check([], [])

calls = []
rl = MagicMock()
rl.Rectangle = lambda x, y, width, height: NS(x=x, y=y, width=width, height=height)
rl.draw_text_ex.side_effect = lambda font, text, *args: calls.append(text)
ui = NS(
  started=True,
  started_time=100.0,
  world_trail_recording=True,
  world_trail_input_flags=True,
  world_trail_predicted_road=True,
  sm=sm,
  always_on_dm=True,
  status='ENGAGED',
)
env = {
  'rl': rl,
  'ui_state': ui,
  'SIDE_PANEL_WIDTH': 72,
  'UIStatus': enums,
  'time': time,
  'trail_fault_label': trail_fault_label,
  'measure_text_cached': lambda *args: NS(x=210.0),
  'road_lines': lambda *_: RoadLines(['Gas pedal'], [], []),
}
draw = tested('selfdrive/ui/mici/onroad/world_trail.py', 'WorldTrailView', 'draw', env)
render = tested('selfdrive/ui/mici/onroad/augmented_road_view.py', 'AugmentedRoadView', '_render', env)
view = NS(_font='medium', _next_read_ms=0, _started_ms=-1, _lines=None)
ar = MagicMock()
ar._world_trail_view.draw.side_effect = lambda *args: draw(view, *args)
ar._driver_state_renderer.render.side_effect = lambda: calls.append('DM')
ar._alert_renderer.will_render.return_value = (NS(visual_alert='steer'), True)
ar._alert_renderer.render.side_effect = lambda _: calls.append('Driving alert')
ar._hud_renderer.render.side_effect = lambda _: calls.append('HUD')
ar.rect = ar._rect = rl.Rectangle(0, 0, 536, 240)
for name, title in [
  ('worldtraild', 'Recording interrupted'),
  ('worldtrailphone', 'Trail server offline'),
  ('worldtrailwifi', 'Trail Wi-Fi offline'),
  (None, 'Gas pedal'),
]:
  calls.clear()
  ui.world_trail_faults = frozenset([name] if name else [])
  view._next_read_ms = 0
  render(ar, None)
  assert calls == [title, 'DM', 'Driving alert', 'HUD'], calls
  print('Production trail and native render calls', calls)
print("PASS simulated production event checks and draw order. No hardware or actual pixels.")
