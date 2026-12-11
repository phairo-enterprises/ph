from openpilot.common.test import OpenpilotTestCase
import openpilot.cereal.messaging as messaging

from openpilot.selfdrive.car.card import platform_for_run
from opendbc.car.honda.values import CAR as HONDA
from opendbc.car.toyota.values import CAR as TOYOTA
from openpilot.selfdrive.test.process_replay import replay_process_with_name


class TestLeads(OpenpilotTestCase):
  def test_accord_pin_and_replay(self):
    toyota = TOYOTA.TOYOTA_COROLLA_TSS2
    accord = HONDA.HONDA_ACCORD_11G
    for pc, replay, fixture in [(False, "1", toyota), (True, None, toyota), (True, "0", toyota), (True, "1", ""), (True, "1", accord)]:
      assert platform_for_run(pc, replay, fixture) == accord
    assert platform_for_run(True, "1", toyota) == toyota

  def test_radar_fault(self):
    # if there's no radar-related can traffic, radard should either not respond or respond with an error
    # this is tightly coupled with underlying car radar_interface implementation, but it's a good sanity check
    def single_iter_pkg():
      # single iter package, with meaningless cans and empty carState/modelV2
      msgs = []
      for _ in range(500):
        can = messaging.new_message("can", 1)
        cs = messaging.new_message("carState")
        cp = messaging.new_message("carParams")
        msgs.append(can.as_reader())
        msgs.append(cs.as_reader())
        msgs.append(cp.as_reader())
      model = messaging.new_message("modelV2")
      msgs.append(model.as_reader())

      return msgs

    msgs = [m for _ in range(3) for m in single_iter_pkg()]
    out = replay_process_with_name("card", msgs, fingerprint=TOYOTA.TOYOTA_COROLLA_TSS2)
    assert any(m.which() == "carParams" and m.carParams.carFingerprint == TOYOTA.TOYOTA_COROLLA_TSS2 for m in out)
    states = [m for m in out if m.which() == "radarTracks"]
    failures = [not state.valid for state in states]

    assert len(states) == 0 or all(failures)

    # Bosch has no radar on the car bus. Check actual replay interface selection.
    honda = replay_process_with_name("card", msgs, fingerprint=HONDA.HONDA_ACCORD_11G)
    assert any(m.which() == "carParams" and m.carParams.carFingerprint == HONDA.HONDA_ACCORD_11G for m in honda)
