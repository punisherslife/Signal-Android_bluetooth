#!/usr/bin/env python3
"""Apply the ephemeral proximity-sensor override patch on top of 0001.

Default behavior remains Signal's route-aware behavior:
- handset/earpiece: proximity on
- speaker/wired/Bluetooth: proximity off
The manual override is call-scoped and resets on route changes and hangup.
"""
from pathlib import Path
import sys

ROOT = Path(sys.argv[1] if len(sys.argv) > 1 else ".").resolve()


def edit(rel: str, replacements: list[tuple[str, str]]) -> None:
    path = ROOT / rel
    text = path.read_text(encoding="utf-8")
    original = text
    for old, new in replacements:
        count = text.count(old)
        if count != 1:
            raise RuntimeError(f"{rel}: expected exactly one match, found {count}: {old[:100]!r}")
        text = text.replace(old, new, 1)
    if text == original:
        raise RuntimeError(f"{rel}: no changes made")
    path.write_text(text, encoding="utf-8")
    print(f"patched {rel}")


def insert_before_outer_class_end(rel: str, snippet: str, guard: str) -> None:
    """Insert a Java member immediately before the outer class' final brace."""
    path = ROOT / rel
    text = path.read_text(encoding="utf-8")
    if guard in text:
        raise RuntimeError(f"{rel}: patch already present: {guard!r}")

    closing = text.rfind("\n}")
    if closing == -1:
        raise RuntimeError(f"{rel}: could not locate outer class closing brace")

    text = text[:closing] + "\n" + snippet.rstrip() + "\n" + text[closing:]
    path.write_text(text, encoding="utf-8")
    print(f"patched {rel}")


# 1) Add a non-persistent override to the existing wake-lock/proximity manager.
edit(
    "app/src/main/java/org/thoughtcrime/securesms/webrtc/locks/LockManager.java",
    [
        (
            "  private boolean     proximityDisabled = false;\n",
            """  private boolean     proximityDisabled = false;
  private Boolean     proximityOverride = null;
  private PhoneState  currentPhoneState = PhoneState.IDLE;
  private boolean     proximityRouteHandset = true;
""",
        ),
        (
            """  public void updatePhoneState(PhoneState state) {
    switch(state) {
      case IDLE:
        setLockState(LockState.SLEEP);
        break;
      case PROCESSING:
        setLockState(LockState.PARTIAL);
        break;
      case INTERACTIVE:
        setLockState(LockState.FULL_WAKE_UP);
        break;
      case IN_HANDS_FREE_CALL:
        setLockState(LockState.PARTIAL);
        proximityDisabled = true;
        break;
      case IN_VIDEO:
        proximityDisabled = true;
        updateInCallLockState();
        break;
      case IN_CALL:
        proximityDisabled = false;
        updateInCallLockState();
        break;
    }
  }
""",
            """  public synchronized void setProximityOverride(boolean enabled) {
    proximityOverride = enabled;
    applyPhoneState(currentPhoneState);
  }

  public synchronized void clearProximityOverride() {
    proximityOverride = null;
    applyPhoneState(currentPhoneState);
  }

  public synchronized void updatePhoneState(PhoneState state) {
    currentPhoneState = state;
    applyPhoneState(state);
  }

  private void applyPhoneState(PhoneState state) {
    switch(state) {
      case IDLE:
        proximityOverride = null;
        proximityDisabled = false;
        setLockState(LockState.SLEEP);
        break;
      case PROCESSING:
        setLockState(LockState.PARTIAL);
        break;
      case INTERACTIVE:
        setLockState(LockState.FULL_WAKE_UP);
        break;
      case IN_HANDS_FREE_CALL:
        if (Boolean.TRUE.equals(proximityOverride)) {
          proximityDisabled = false;
          updateInCallLockState();
        } else {
          proximityDisabled = true;
          setLockState(LockState.PARTIAL);
        }
        break;
      case IN_VIDEO:
        proximityDisabled = !Boolean.TRUE.equals(proximityOverride);
        updateInCallLockState();
        break;
      case IN_CALL:
        proximityDisabled = proximityOverride != null ? !proximityOverride : !proximityRouteHandset;
        updateInCallLockState();
        break;
    }
  }
""",
        ),
    ],
)

# Bind automatic proximity to the actual route, even when a later phone-state
# callback still reports IN_CALL. A route change clears the manual override.
insert_before_outer_class_end(
    "app/src/main/java/org/thoughtcrime/securesms/webrtc/locks/LockManager.java",
    """
  public synchronized void onAudioRouteChanged(boolean handset, boolean resetOverride) {
    boolean changed = proximityRouteHandset != handset || (resetOverride && proximityOverride != null);
    proximityRouteHandset = handset;
    if (resetOverride) {
      proximityOverride = null;
    }
    if (changed) {
      applyPhoneState(currentPhoneState);
    }
  }

  public synchronized boolean isProximityEnabled() {
    return !proximityDisabled && (currentPhoneState == PhoneState.IN_CALL ||
                                 currentPhoneState == PhoneState.IN_VIDEO ||
                                 currentPhoneState == PhoneState.IN_HANDS_FREE_CALL);
  }
""",
    "public synchronized void onAudioRouteChanged(",
)

# Disabling proximity should release the screen immediately. Keep the stock
# wait-for-far behavior on ordinary hangup, where proximityDisabled is false.
lock_path = ROOT / "app/src/main/java/org/thoughtcrime/securesms/webrtc/locks/LockManager.java"
lock_text = lock_path.read_text(encoding="utf-8")
if lock_text.count("        proximityLock.release();") != 4:
    raise RuntimeError("Unexpected LockManager proximity-release shape")
lock_path.write_text(lock_text.replace("        proximityLock.release();",
                                      "        proximityLock.release(!proximityDisabled);"), encoding="utf-8")
edit(
    "app/src/main/java/org/thoughtcrime/securesms/webrtc/locks/ProximityLock.java",
    [
        ("  public void release() {\n", "  public void release(boolean waitForNoProximity) {\n"),
        ("    proximityLock.release(PowerManager.RELEASE_FLAG_WAIT_FOR_NO_PROXIMITY);",
         "    proximityLock.release(waitForNoProximity ? PowerManager.RELEASE_FLAG_WAIT_FOR_NO_PROXIMITY : 0);"),
    ],
)

# 2) Keep LockManager private. Expose the proximity operations/state we need
# through SignalCallManager, which is already the call UI's public dependency.
insert_before_outer_class_end(
    "app/src/main/java/org/thoughtcrime/securesms/service/webrtc/SignalCallManager.java",
    """
  public void setProximityOverride(boolean enabled) {
    lockManager.setProximityOverride(enabled);
  }

  public void clearProximityOverride() {
    lockManager.clearProximityOverride();
  }

  public boolean isProximityEnabled() {
    return lockManager.isProximityEnabled();
  }
""",
    "public void setProximityOverride(boolean enabled)",
)

# 3) Forget the override whenever the logical audio route changes and on call shutdown.
# 0001 already added the routeChanged block for HQ Bluetooth; extend that same block.
edit(
    "app/src/main/java/org/thoughtcrime/securesms/service/webrtc/ActiveCallManager.kt",
    [
        (
            """    signalAudioManager?.shutdown()
    signalAudioManager = null

    unregisterNetworkReceiver()
""",
            """    signalAudioManager?.shutdown()
    signalAudioManager = null
    callManager.lockManager.clearProximityOverride()

    unregisterNetworkReceiver()
""",
        ),
        (
            """    if (routeChanged) {
      signalAudioManager?.handleCommand(AudioManagerCommand.SetHighQualityBluetoothAudio(false))
    }
""",
            """    if (routeChanged) {
      signalAudioManager?.handleCommand(AudioManagerCommand.SetHighQualityBluetoothAudio(false))
    }
    callManager.lockManager.onAudioRouteChanged(activeDevice == SignalAudioManager.AudioDevice.EARPIECE, routeChanged)
""",
        ),
    ],
)

# 4) UI state is nullable: null means automatic route behavior.
edit(
    "app/src/main/java/org/thoughtcrime/securesms/components/webrtc/v2/CallScreenState.kt",
    [
        (
            "  val isLocalScreenSharing: Boolean = false,\n  val highQualityBluetoothAudioEnabled: Boolean = false\n",
            "  val isLocalScreenSharing: Boolean = false,\n  val highQualityBluetoothAudioEnabled: Boolean = false,\n  val proximityOverride: Boolean? = null\n",
        )
    ],
)

# 5) Add a second switch to the same three-dot popup.
edit(
    "app/src/main/java/org/thoughtcrime/securesms/components/webrtc/v2/AdditionalActionsPopup.kt",
    [
        (
            "  val isHighQualityBluetoothAudioEnabled: Boolean = false,\n  val isGroupCall: Boolean = true,\n",
            "  val isHighQualityBluetoothAudioEnabled: Boolean = false,\n  val isProximitySensorEnabled: Boolean = false,\n  val isGroupCall: Boolean = true,\n",
        ),
        (
            "  fun onHighQualityBluetoothAudioClick(enabled: Boolean)\n",
            "  fun onHighQualityBluetoothAudioClick(enabled: Boolean)\n  fun onProximitySensorClick(enabled: Boolean)\n",
        ),
        (
            "    override fun onHighQualityBluetoothAudioClick(enabled: Boolean) = Unit\n",
            "    override fun onHighQualityBluetoothAudioClick(enabled: Boolean) = Unit\n    override fun onProximitySensorClick(enabled: Boolean) = Unit\n",
        ),
        (
            """      displayHighQualityBluetoothToggle = state.displayHighQualityBluetoothToggle,
      isHighQualityBluetoothAudioEnabled = state.isHighQualityBluetoothAudioEnabled,
      onHighQualityBluetoothAudioClick = state.listener::onHighQualityBluetoothAudioClick,
""",
            """      displayHighQualityBluetoothToggle = state.displayHighQualityBluetoothToggle,
      isHighQualityBluetoothAudioEnabled = state.isHighQualityBluetoothAudioEnabled,
      onHighQualityBluetoothAudioClick = state.listener::onHighQualityBluetoothAudioClick,
      isProximitySensorEnabled = state.isProximitySensorEnabled,
      onProximitySensorClick = state.listener::onProximitySensorClick,
""",
        ),
        (
            """  displayHighQualityBluetoothToggle: Boolean = false,
  isHighQualityBluetoothAudioEnabled: Boolean = false,
  onHighQualityBluetoothAudioClick: (Boolean) -> Unit = {},
""",
            """  displayHighQualityBluetoothToggle: Boolean = false,
  isHighQualityBluetoothAudioEnabled: Boolean = false,
  onHighQualityBluetoothAudioClick: (Boolean) -> Unit = {},
  isProximitySensorEnabled: Boolean = false,
  onProximitySensorClick: (Boolean) -> Unit = {},
""",
        ),
        (
            """    if (displayHighQualityBluetoothToggle) {
      CallScreenMenuToggle(
        title = stringResource(R.string.CallOverflowPopupWindow__high_quality_bluetooth_audio),
        checked = isHighQualityBluetoothAudioEnabled,
        onCheckedChange = onHighQualityBluetoothAudioClick
      )
    }
""",
            """    if (displayHighQualityBluetoothToggle) {
      CallScreenMenuToggle(
        title = stringResource(R.string.CallOverflowPopupWindow__high_quality_bluetooth_audio),
        checked = isHighQualityBluetoothAudioEnabled,
        onCheckedChange = onHighQualityBluetoothAudioClick
      )
    }
    CallScreenMenuToggle(
      title = stringResource(R.string.CallOverflowPopupWindow__proximity_sensor),
      checked = isProximitySensorEnabled,
      onCheckedChange = onProximitySensorClick
    )
""",
        ),
    ],
)

# 6) Derive automatic proximity state from the selected route and use manual
# override only until the route changes.
edit(
    "app/src/main/java/org/thoughtcrime/securesms/components/webrtc/v2/CallScreen.kt",
    [
        (
            """    callScreenState.highQualityBluetoothAudioEnabled,
    callControlsState.displayEndCallButton,
""",
            """    callScreenState.highQualityBluetoothAudioEnabled,
    callScreenState.proximityOverride,
    callControlsState.displayEndCallButton,
""",
        ),
        (
            """      isHighQualityBluetoothAudioEnabled = callScreenState.highQualityBluetoothAudioEnabled,
      isGroupCall = callControlsState.isGroupCall,
""",
            """      isHighQualityBluetoothAudioEnabled = callScreenState.highQualityBluetoothAudioEnabled,
      isProximitySensorEnabled = callScreenState.proximityOverride ?: (callControlsState.audioOutput == WebRtcAudioOutput.HANDSET),
      isGroupCall = callControlsState.isGroupCall,
""",
        ),
    ],
)

# 7) Hook the switch to LockManager; extend the route UI reset from patch 0001.
edit(
    "app/src/main/java/org/thoughtcrime/securesms/components/webrtc/v2/ComposeCallScreenMediator.kt",
    [
        (
            """      LaunchedEffect(callControlsState.audioOutput) {
        callScreenViewModel.callScreenState.update { it.copy(highQualityBluetoothAudioEnabled = false) }
      }
""",
            """      LaunchedEffect(callControlsState.audioOutput) {
        callScreenViewModel.callScreenState.update {
          it.copy(
            highQualityBluetoothAudioEnabled = false,
            proximityOverride = null
          )
        }
      }
""",
        ),
        (
            """  override fun onScreenShareClick(sharing: Boolean) {
""",
            """  override fun onProximitySensorClick(enabled: Boolean) {
    AppDependencies.signalCallManager.setProximityOverride(enabled)
    callScreenViewModel.callScreenState.update { it.copy(proximityOverride = enabled) }
  }

  override fun onScreenShareClick(sharing: Boolean) {
""",
        ),
    ],
)

edit(
    "app/src/main/res/values/strings.xml",
    [
        (
            "    <string name=\"CallOverflowPopupWindow__high_quality_bluetooth_audio\">High quality Bluetooth audio</string>\n",
            """    <string name="CallOverflowPopupWindow__high_quality_bluetooth_audio">High quality Bluetooth audio</string>
    <!-- A temporary call switch overriding the route-derived proximity sensor behavior. -->
    <string name="CallOverflowPopupWindow__proximity_sensor">Proximity sensor</string>
""",
        )
    ],
)

print("Proximity override patch applied successfully")
