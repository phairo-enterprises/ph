from collections.abc import Callable
import time

import pyray as rl
from openpilot.cereal import log
from openpilot.common.qrcode import make_texture

from openpilot.system.ui.widgets.scroller import NavScroller
from openpilot.selfdrive.ui.mici.widgets.button import BigButton, BigParamControl, BigMultiParamToggle, BigToggle, GreyBigButton
from openpilot.selfdrive.ui.mici.widgets.dialog import BigConfirmationCircleButton, BigDialog
from openpilot.system.ui.lib.application import FontWeight, gui_app
from openpilot.selfdrive.ui.layouts.settings.common import restart_needed_callback
from openpilot.selfdrive.ui.ui_state import ui_state
from openpilot.world_trails.display import phone_pairing, settings_parked, trail_fault_label
from openpilot.world_trails.direct_link import join_details

PERSONALITY_TO_INT = log.LongitudinalPersonality.schema.enumerants


class ExperimentalModeConfirmPage(NavScroller):
  def __init__(self, on_confirm: Callable[[], None]):
    super().__init__()

    accept = BigConfirmationCircleButton("enable\nexperimental mode",
                                         gui_app.texture("icons_mici/setup/driver_monitoring/dm_check.png", 64, 64),
                                         lambda: self.dismiss(on_confirm))

    self._scroller.add_widgets([
      GreyBigButton("enabling\nexperimental mode", "scroll to continue",
                    gui_app.texture("icons_mici/setup/warning.png", 64, 64)),
      GreyBigButton("", "openpilot defaults to driving in chill mode."),
      GreyBigButton("", "Experimental mode enables alpha-level features that aren't ready for chill mode."),
      GreyBigButton("End-to-End Longitudinal Control"),
      GreyBigButton("", "Let the driving model control the gas and brakes."),
      GreyBigButton("", "openpilot will drive as it thinks a human would, including stopping for red lights and stop signs."),
      GreyBigButton("", "The set speed will only act as an upper bound."),
      GreyBigButton("", "This is an alpha quality feature; mistakes should be expected."),
      GreyBigButton("New Driving Visualization"),
      GreyBigButton("", "The path will change colors to communicate acceleration intent."),
      GreyBigButton("", "Red for braking, green for acceleration, and gray for coasting."),
      accept,
    ])


class ParkedTrailToggle(BigParamControl):
  def __init__(self, label: str, key: str):
    super().__init__(label, key)
    self.set_enabled(lambda: settings_parked(ui_state))

  def _handle_mouse_release(self, mouse_pos):
    if settings_parked(ui_state):
      super()._handle_mouse_release(mouse_pos)


class TrailPairingDialog(BigDialog):
  def __init__(self):
    super().__init__("pair trail phone", "")
    self._next_read_ms = 0
    self._details = None
    self._open_page = False
    self._texture = None
    self.set_click_callback(self._switch_qr)

  def _release_qr(self):
    if self._texture is not None:
      rl.unload_texture(self._texture)
      self._texture = None

  def _switch_qr(self):
    if self._details and settings_parked(ui_state):
      self._open_page = not self._open_page
      self._release_qr()

  def hide_event(self):
    self._details = None
    self._release_qr()
    super().hide_event()

  def _update_state(self):
    super()._update_state()
    if not settings_parked(ui_state):
      self._details = None
      self._release_qr()
      self._card.set_value("")
      if not self.is_dismissing:
        self.dismiss()
      return
    now = time.monotonic_ns() // 1_000_000
    if now >= self._next_read_ms:
      direct = ui_state.params.get_bool("WorldTrailDirect")
      # A recorder outage must leave access to saved drives available.
      pairing_services = {"worldtrailwifi", "worldtrailphone"} if direct else {"worldtrailphone"}
      fault = trail_fault_label(ui_state.world_trail_faults & pairing_services)
      details = join_details() if direct and not fault else None
      if details != self._details:
        self._open_page = False
        self._release_qr()
        self._details = details
      if fault:
        self._card.set_value(f"{fault}. Retrying.")
      elif not details:
        self._card.set_value("Waiting for direct Wi-Fi." if direct else
                             phone_pairing(now) or "Connect the comma and phone to the same Wi-Fi.")
      self._next_read_ms = now + 1000

  def _render(self, rect):
    if not self._details:
      return super()._render(rect)
    if self._texture is None:
      self._texture = make_texture(self._details["url" if self._open_page else "wifiQR"])
    size = int(rect.height - 24)
    rl.draw_texture_ex(self._texture, rl.Vector2(rect.x + 12, rect.y + 12), 0, size / self._texture.height, rl.WHITE)
    pos = rl.Vector2(rect.x + size + 26, rect.y + rect.height * 0.25)
    title = "Open local page" if self._open_page else "Join trail Wi-Fi"
    rl.draw_text_ex(gui_app.font(FontWeight.BOLD), title, pos, 29, 0, rl.WHITE)
    value = self._details["url" if self._open_page else "ssid"]
    rl.draw_text_ex(gui_app.font(FontWeight.MEDIUM), value, rl.Vector2(pos.x, pos.y + 40), 18, 0, rl.LIGHTGRAY)
    action = "Tap for Wi-Fi QR" if self._open_page else "Tap for browser QR"
    rl.draw_text_ex(gui_app.font(FontWeight.MEDIUM), action, rl.Vector2(pos.x, pos.y + 78), 21, 0, rl.WHITE)


class TogglesLayoutMici(NavScroller):
  def __init__(self):
    super().__init__()

    self._personality_toggle = BigMultiParamToggle("driving personality", "LongitudinalPersonality", ["aggressive", "standard", "relaxed"])
    self._experimental_btn = BigToggle("experimental mode", initial_state=ui_state.params.get_bool("ExperimentalMode"),
                                       toggle_callback=self._on_experimental_mode)
    is_metric_toggle = BigParamControl("use metric units", "IsMetric")
    ldw_toggle = BigParamControl("lane departure warnings", "IsLdwEnabled")
    always_on_dm_toggle = BigParamControl("always-on driver monitor", "AlwaysOnDM")
    record_front = BigParamControl("record & upload cabin camera", "RecordFront", toggle_callback=restart_needed_callback)
    record_mic = BigParamControl("record & upload mic audio", "RecordAudio", toggle_callback=restart_needed_callback)
    record_trail = ParkedTrailToggle("record & show ball", "WorldTrailRecording")
    show_road = ParkedTrailToggle("show predicted road", "WorldTrailPredictedRoad")
    show_flags = ParkedTrailToggle("show drive inputs", "WorldTrailInputFlags")
    direct_wifi = ParkedTrailToggle("direct trail Wi-Fi", "WorldTrailDirect")
    pair_trail = BigButton("pair trail phone", "World’s Fastest")
    self._pair_trail = pair_trail
    pair_trail.set_enabled(lambda: settings_parked(ui_state))
    pair_trail.set_click_callback(lambda: gui_app.push_widget(TrailPairingDialog()) if settings_parked(ui_state) else None)
    enable_openpilot = BigParamControl("enable sunnypilot", "OpenpilotEnabledToggle", toggle_callback=restart_needed_callback)

    self._scroller.add_widgets([
      self._personality_toggle,
      self._experimental_btn,
      is_metric_toggle,
      ldw_toggle,
      always_on_dm_toggle,
      record_front,
      record_mic,
      record_trail,
      show_road,
      show_flags,
      direct_wifi,
      pair_trail,
      enable_openpilot,
    ])

    # Toggle lists
    self._refresh_toggles = (
      ("ExperimentalMode", self._experimental_btn),
      ("IsMetric", is_metric_toggle),
      ("IsLdwEnabled", ldw_toggle),
      ("AlwaysOnDM", always_on_dm_toggle),
      ("RecordFront", record_front),
      ("RecordAudio", record_mic),
      ("WorldTrailRecording", record_trail),
      ("WorldTrailPredictedRoad", show_road),
      ("WorldTrailInputFlags", show_flags),
      ("WorldTrailDirect", direct_wifi),
      ("OpenpilotEnabledToggle", enable_openpilot),
    )

    enable_openpilot.set_enabled(lambda: not ui_state.engaged)
    record_front.set_enabled(False if ui_state.params.get_bool("RecordFrontLock") else (lambda: not ui_state.engaged))
    record_mic.set_enabled(lambda: not ui_state.engaged)

    if ui_state.params.get_bool("ShowDebugInfo"):
      gui_app.set_show_touches(True)
      gui_app.set_show_fps(True)

    ui_state.add_engaged_transition_callback(self._update_toggles)

  def _update_state(self):
    super()._update_state()

    status = trail_fault_label(ui_state.world_trail_faults) or "World’s Fastest"
    if self._pair_trail.get_value() != status:
      self._pair_trail.set_value(status)

    if ui_state.sm.updated["selfdriveState"]:
      personality = PERSONALITY_TO_INT[ui_state.sm["selfdriveState"].personality]
      if personality != ui_state.personality and ui_state.started:
        self._personality_toggle.set_value(self._personality_toggle._options[personality])
      ui_state.personality = personality

  def show_event(self):
    super().show_event()
    self._update_toggles()

  def _update_toggles(self):
    ui_state.update_params()

    # CP gating for experimental mode
    if ui_state.CP is not None:
      if ui_state.has_longitudinal_control:
        self._experimental_btn.set_visible(True)
        self._personality_toggle.set_visible(True)
      else:
        # no long for now
        self._experimental_btn.set_visible(False)
        self._experimental_btn.set_checked(False)
        self._personality_toggle.set_visible(False)
        ui_state.params.remove("ExperimentalMode")

    # Refresh toggles from params to mirror external changes
    for key, item in self._refresh_toggles:
      item.set_checked(ui_state.params.get_bool(key))

  def _on_experimental_mode(self, state: bool):
    if state and not ui_state.params.get_bool("ExperimentalModeConfirmed"):
      # Don't show enabled state until confirm
      self._experimental_btn.set_checked(False)

      def on_confirm():
        ui_state.params.put_bool("ExperimentalModeConfirmed", True)
        ui_state.params.put_bool("ExperimentalMode", True)
        self._experimental_btn.set_checked(True)

      gui_app.push_widget(ExperimentalModeConfirmPage(on_confirm))
    else:
      ui_state.params.put_bool("ExperimentalMode", state)
