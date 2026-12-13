#!/usr/bin/env python3
"""Fix three UI-state issues on top of patches 0001..0009.

1) 1:1 maximize swaps the main and small video views. Both small previews
   support tap-to-expand; the expanded remote preview can swap back or switch
   the local camera. Stock focused/blurred presentation is bypassed for swaps.
2) The proximity switch displays the effective LockManager proximity setting,
   so recreating the Compose/PiP UI cannot visually reset the toggle while the
   sensor override is still active.
3) The HQ Bluetooth switch restores its UI from the live SignalAudioManager
   state when the call UI is recreated, instead of blindly resetting OFF on
   the first LaunchedEffect(audioOutput) after returning from PiP.

The existing reset semantics are preserved:
- proximity override clears on logical audio-route changes (patch 0002)
- HQ Bluetooth clears on real logical audio-route changes (patch 0001)
- both are call-scoped and clear with call/audio-manager shutdown
- no persistence is added to either temporary toggle
"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(sys.argv[1] if len(sys.argv) > 1 else ".").resolve()
LOCK_MANAGER = ROOT / "app/src/main/java/org/thoughtcrime/securesms/webrtc/locks/LockManager.java"
SIGNAL_CALL_MANAGER = ROOT / "app/src/main/java/org/thoughtcrime/securesms/service/webrtc/SignalCallManager.java"
CALL_SCREEN = ROOT / "app/src/main/java/org/thoughtcrime/securesms/components/webrtc/v2/CallScreen.kt"
COMPOSE_MEDIATOR = ROOT / "app/src/main/java/org/thoughtcrime/securesms/components/webrtc/v2/ComposeCallScreenMediator.kt"
ACTIVE_CALL_MANAGER = ROOT / "app/src/main/java/org/thoughtcrime/securesms/service/webrtc/ActiveCallManager.kt"
SIGNAL_AUDIO_MANAGER = ROOT / "app/src/main/java/org/thoughtcrime/securesms/webrtc/audio/SignalAudioManager.kt"
REMOTE_PIP = ROOT / "app/src/main/java/org/thoughtcrime/securesms/components/webrtc/v2/MoveableRemoteVideoRenderer.kt"


def die(message: str) -> None:
    raise RuntimeError(f"0010-preview-proximity-state-fix: {message}")


def read(path: Path) -> str:
    if not path.exists():
        die(f"missing expected Signal source file: {path}")
    return path.read_text(encoding="utf-8")


def write(path: Path, text: str) -> None:
    path.write_text(text, encoding="utf-8")


def replace_once(text: str, old: str, new: str, label: str) -> str:
    count = text.count(old)
    if count != 1:
        die(f"{label}: expected exactly one match, found {count}")
    return text.replace(old, new, 1)


def patch_lock_manager(text: str) -> str:
    if "getProximityOverride()" in text:
        die("LockManager.java already contains the 0010 proximity getter")

    old = '''  public synchronized void setProximityOverride(boolean enabled) {
    proximityOverride = enabled;
    applyPhoneState(currentPhoneState);
  }

  public synchronized void clearProximityOverride() {
'''
    new = '''  public synchronized void setProximityOverride(boolean enabled) {
    proximityOverride = enabled;
    applyPhoneState(currentPhoneState);
  }

  public synchronized Boolean getProximityOverride() {
    return proximityOverride;
  }

  public synchronized void clearProximityOverride() {
'''
    return replace_once(text, old, new, "LockManager proximity getter")


def patch_signal_call_manager(text: str) -> str:
    if "public Boolean getProximityOverride()" in text:
        die("SignalCallManager.java already contains the 0010 proximity getter")

    old = '''  public void setProximityOverride(boolean enabled) {
    lockManager.setProximityOverride(enabled);
  }

  public void clearProximityOverride() {
'''
    new = '''  public void setProximityOverride(boolean enabled) {
    lockManager.setProximityOverride(enabled);
  }

  public Boolean getProximityOverride() {
    return lockManager.getProximityOverride();
  }

  public void clearProximityOverride() {
'''
    return replace_once(text, old, new, "SignalCallManager proximity getter")

def patch_signal_audio_manager(text: str) -> str:
    if "fun isHighQualityBluetoothAudioEnabled()" in text:
        die("SignalAudioManager.kt already contains the 0010 HQ-state getter")

    # Patch 0004 adds a gain-controller call inside the setter. Match only the
    # declaration so the getter does not depend on an obsolete pre-0004 body.
    old = '''  protected abstract fun selectAudioDevice(recipientId: RecipientId?, device: Int, isId: Boolean)
'''
    new = '''  protected abstract fun selectAudioDevice(recipientId: RecipientId?, device: Int, isId: Boolean)

  fun isHighQualityBluetoothAudioEnabled(): Boolean {
    return hqBluetoothAudioEnabled
  }

'''
    text = replace_once(text, old, new, "SignalAudioManager HQ-state getter")
    return replace_once(text, "  protected var hqBluetoothAudioEnabled = false\n",
                        "\n  @Volatile\n  protected var hqBluetoothAudioEnabled = false\n",
                        "cross-thread HQ-state visibility")


def patch_active_call_manager(text: str) -> str:
    if "fun isHighQualityBluetoothAudioEnabled(): Boolean" in text:
        die("ActiveCallManager.kt already contains the 0010 HQ-state getter")

    old = '''    @JvmStatic
    fun sendAudioManagerCommand(context: Context, command: AudioManagerCommand) {
      activeCallManagerLock.withLock {
        if (activeCallManager == null) {
          activeCallManager = ActiveCallManager(context)
        }
        activeCallManager!!.sendAudioCommand(command)
      }
    }
'''
    new = '''    @JvmStatic
    fun sendAudioManagerCommand(context: Context, command: AudioManagerCommand) {
      activeCallManagerLock.withLock {
        if (activeCallManager == null) {
          activeCallManager = ActiveCallManager(context)
        }
        activeCallManager!!.sendAudioCommand(command)
      }
    }

    @JvmStatic
    fun supportsHighQualityBluetoothAudio(): Boolean {
      val manager = activeCallManager?.signalAudioManager
      return manager != null && manager !is TelecomAudioManager
    }

    @JvmStatic
    fun isHighQualityBluetoothAudioEnabled(): Boolean {
      return activeCallManager?.signalAudioManager?.isHighQualityBluetoothAudioEnabled() ?: false
    }
'''
    # UI reads a snapshot. Never block Compose on a manager handoff/shutdown.
    for declaration in ("    private var activeCallManager: ActiveCallManager? = null",
                        "  private var signalAudioManager: SignalAudioManager? = null"):
        indent = declaration[:len(declaration) - len(declaration.lstrip())]
        prefix = "" if "\n\n" + declaration in text else "\n"
        text = replace_once(text, declaration, prefix + indent + "@Volatile\n" + declaration,
                            "publish audio manager identity")
    return replace_once(text, old, new, "ActiveCallManager HQ-state getter")


def patch_compose_mediator(text: str) -> str:
    marker = "highQualityBluetoothAudioEnabled = ActiveCallManager.isHighQualityBluetoothAudioEnabled()"
    if marker in text:
        die("ComposeCallScreenMediator.kt already appears to contain the 0010 HQ-state restore")

    old = '''      LaunchedEffect(callControlsState.audioOutput) {
        callScreenViewModel.callScreenState.update {
          it.copy(
            highQualityBluetoothAudioEnabled = false,
            proximityOverride = null
          )
        }
      }
'''
    new = '''      LaunchedEffect(callControlsState.audioOutput) {
        callScreenViewModel.callScreenState.update {
          it.copy(
            highQualityBluetoothAudioEnabled = ActiveCallManager.isHighQualityBluetoothAudioEnabled(),
            proximityOverride = AppDependencies.signalCallManager.proximityOverride
          )
        }
      }
'''
    text = replace_once(text, old, new, "restore live temporary-toggle state after UI recreation")
    text = replace_once(text,
        "      val callControlsState by viewModel.getCallControlsState().collectAsStateWithLifecycle(CallControlsState())\n",
        "      val baseCallControlsState by viewModel.getCallControlsState().collectAsStateWithLifecycle(CallControlsState())\n",
        "base controls state")
    anchor = "      val dialog by callScreenViewModel.dialog.collectAsStateWithLifecycle(CallScreenDialogType.NONE)\n"
    controls = """      val showSelfPreview by org.thoughtcrime.securesms.service.webrtc.InCallSelfPreviewPreference.shown.collectAsStateWithLifecycle()
      val singleRemote = callParticipantsPagerState.callParticipants.singleOrNull()
      val swapCanHideControls = webRtcCallState.inOngoingCall &&
        showSelfPreview &&
        !baseCallControlsState.isGroupCall &&
        !callScreenState.isLocalScreenSharing &&
        !isLocalScreenSharing &&
        !callParticipantsState.localParticipant.isScreenSharing &&
        callParticipantsState.localParticipant.isVideoEnabled &&
        singleRemote != null &&
        !singleRemote.isScreenSharing &&
        localRenderState == WebRtcLocalRenderState.FOCUSED
      val callControlsState = remember(baseCallControlsState, swapCanHideControls) {
        if (swapCanHideControls) baseCallControlsState.copy(skipHiddenState = false) else baseCallControlsState
      }
"""
    return replace_once(text, anchor, controls + anchor, "allow hiding controls while local camera is the main view")


def patch_call_screen(text: str) -> str:
    if "signalCallManager.proximityOverride" in text or "swappedRemoteExpanded" in text:
        die("CallScreen.kt already appears to contain 0010")

    text = replace_once(text,
        "      isProximitySensorEnabled = callScreenState.proximityOverride ?: (callControlsState.audioOutput == WebRtcAudioOutput.HANDSET),\n",
        "      isProximitySensorEnabled = proximityEnabled,\n",
        "proximity UI source of truth")
    text = replace_once(text,
        "  val additionalActionsState = remember(\n",
        "  val proximityEnabled = org.thoughtcrime.securesms.dependencies.AppDependencies.signalCallManager.isProximityEnabled\n"
        "  val showHqBluetooth = callControlsState.audioOutput == WebRtcAudioOutput.BLUETOOTH_HEADSET &&\n"
        "    org.thoughtcrime.securesms.service.webrtc.ActiveCallManager.supportsHighQualityBluetoothAudio()\n"
        "  val additionalActionsState = remember(\n    showHqBluetooth,\n    proximityEnabled,\n",
        "refresh proximity UI when effective sensor state changes")
    text = replace_once(text,
        "      displayHighQualityBluetoothToggle = callControlsState.audioOutput == WebRtcAudioOutput.BLUETOOTH_HEADSET,",
        "      displayHighQualityBluetoothToggle = showHqBluetooth,",
        "only offer media routing when Signal owns audio")


    old = '''        val oneToOneSwapEligible = showSelfPreviewInCall &&
          !callControlsState.isGroupCall &&
          localParticipant.isVideoEnabled &&
          callParticipantsPagerState.callParticipants.size == 1
        val oneToOneSwapActive = oneToOneSwapEligible &&
          localRenderState == WebRtcLocalRenderState.FOCUSED
        val oneToOneRemoteParticipant = if (oneToOneSwapActive) {
          callParticipantsPagerState.callParticipants.first()
        } else {
          null
        }
        val previewVideoLandscape = if (oneToOneRemoteParticipant != null) {
          rememberIsLocalVideoLandscape(oneToOneRemoteParticipant)
        } else {
          isLocalVideoLandscape
        }
        val layoutLocalRenderState = when {
          oneToOneSwapActive -> WebRtcLocalRenderState.SMALL_RECTANGLE
          !showSelfPreviewInCall -> WebRtcLocalRenderState.GONE
          else -> localRenderState
        }
'''
    new = '''        val singleRemoteParticipant = callParticipantsPagerState.callParticipants.singleOrNull()
        val oneToOneSwapEligible = !callControlsState.isGroupCall &&
          !callScreenState.isLocalScreenSharing &&
          !localParticipant.isScreenSharing &&
          localParticipant.isVideoEnabled &&
          singleRemoteParticipant != null &&
          !singleRemoteParticipant.isScreenSharing
        val oneToOneSwapActive = showSelfPreviewInCall &&
          oneToOneSwapEligible &&
          localRenderState == WebRtcLocalRenderState.FOCUSED
        val oneToOneRemoteParticipant = if (oneToOneSwapActive) {
          singleRemoteParticipant
        } else {
          null
        }
        var swappedRemoteExpanded by remember(oneToOneSwapActive, oneToOneRemoteParticipant?.callParticipantId) {
          mutableStateOf(false)
        }
        val previewVideoLandscape = if (oneToOneRemoteParticipant != null) {
          rememberIsLocalVideoLandscape(oneToOneRemoteParticipant)
        } else {
          isLocalVideoLandscape
        }
        val layoutLocalRenderState = when {
          oneToOneSwapActive -> {
            if (swappedRemoteExpanded) {
              WebRtcLocalRenderState.EXPANDED
            } else {
              WebRtcLocalRenderState.SMALL_RECTANGLE
            }
          }

          !showSelfPreviewInCall -> WebRtcLocalRenderState.GONE
          else -> localRenderState
        }
'''
    text = replace_once(text, old, new, "true swap layout with expandable remote preview")

    # 0008 already puts the local video in the main slot during a swap. Keep
    # that renderer: mapping FOCUSED to a preview size prevents stock focus blur.
    old = '''              MoveableRemoteVideoRenderer(
                remoteParticipant = swappedRemote,
                onSwapClick = onLocalPictureInPictureFocusClicked,
                isVideoLandscape = previewVideoLandscape,
                margin = pipMargin,
                modifier = Modifier.fillMaxSize()
              )
'''
    new = '''              MoveableRemoteVideoRenderer(
                remoteParticipant = swappedRemote,
                expanded = swappedRemoteExpanded,
                onClick = { swappedRemoteExpanded = !swappedRemoteExpanded },
                isMoreThanOneCameraAvailable = localParticipant.isMoreThanOneCameraAvailable,
                onToggleCameraDirectionClick = callScreenControlsListener::onCameraDirectionChanged,
                onSwapClick = onLocalPictureInPictureFocusClicked,
                isVideoLandscape = previewVideoLandscape,
                margin = pipMargin,
                modifier = Modifier.fillMaxSize()
              )
'''
    return replace_once(text, old, new, "remote preview controls act on the local camera")


def patch_remote_renderer(text: str) -> str:
    text = replace_once(text, "import androidx.compose.material3.Icon\n",
                        "import androidx.compose.material3.Icon\nimport androidx.compose.material3.IconButton\n",
                        "remote preview IconButton import")
    text = replace_once(text, "import androidx.compose.ui.res.stringResource\n",
                        "import androidx.compose.ui.res.painterResource\nimport androidx.compose.ui.res.stringResource\n",
                        "remote preview camera icon import")
    text = replace_once(text, "  remoteParticipant: CallParticipant,\n",
                        "  remoteParticipant: CallParticipant,\n"
                        "  expanded: Boolean,\n"
                        "  onClick: () -> Unit,\n"
                        "  isMoreThanOneCameraAvailable: Boolean,\n"
                        "  onToggleCameraDirectionClick: () -> Unit,\n",
                        "remote preview controls")
    text = replace_once(text,
                        "  val baseSize = rememberSelfPipSize(WebRtcLocalRenderState.SMALL_RECTANGLE)\n",
                        "  val previewRenderState = if (expanded) {\n"
                        "    WebRtcLocalRenderState.EXPANDED\n"
                        "  } else {\n"
                        "    WebRtcLocalRenderState.SMALL_RECTANGLE\n"
                        "  }\n"
                        "  val cornerSize = if (expanded) {\n"
                        "    CallScreenMetrics.ExpandedRendererCornerSize\n"
                        "  } else {\n"
                        "    CallScreenMetrics.OverflowParticipantRendererCornerSize\n"
                        "  }\n"
                        "  val baseSize = rememberSelfPipSize(previewRenderState)\n",
                        "stock compact and expanded preview sizes")
    text = replace_once(text,
                        "        .clip(RoundedCornerShape(16.dp))\n",
                        "        .clip(RoundedCornerShape(cornerSize))\n"
                        "        .clickable(onClick = onClick)\n",
                        "tap to expand or collapse remote preview")
    old = '''      Box(
        contentAlignment = Alignment.Center,
        modifier = Modifier
          .align(Alignment.TopEnd)
          .padding(8.dp)
          .size(36.dp)
          .background(color = MaterialTheme.colorScheme.secondaryContainer, shape = CircleShape)
          .clickable(onClick = onSwapClick)
      ) {
        Icon(
          imageVector = ImageVector.vectorResource(CoreUiR.drawable.symbol_maximize_24),
          tint = MaterialTheme.colorScheme.onSecondaryContainer,
          contentDescription = stringResource(R.string.MoveableLocalVideoRenderer__swap_video),
          modifier = Modifier.size(20.dp)
        )
      }
'''
    new = '''      if (expanded) {
        IconButton(
          onClick = onSwapClick,
          modifier = Modifier
            .align(Alignment.TopEnd)
            .padding(8.dp)
            .size(48.dp)
            .background(color = MaterialTheme.colorScheme.secondaryContainer, shape = CircleShape)
        ) {
          Icon(
            imageVector = ImageVector.vectorResource(CoreUiR.drawable.symbol_maximize_24),
            tint = MaterialTheme.colorScheme.onSecondaryContainer,
            contentDescription = stringResource(R.string.MoveableLocalVideoRenderer__swap_video),
            modifier = Modifier.size(24.dp)
          )
        }

        if (isMoreThanOneCameraAvailable) {
          IconButton(
            onClick = onToggleCameraDirectionClick,
            modifier = Modifier
              .align(Alignment.BottomEnd)
              .padding(10.dp)
              .size(48.dp)
              .background(color = MaterialTheme.colorScheme.secondaryContainer, shape = CircleShape)
          ) {
            Icon(
              painter = painterResource(R.drawable.symbol_switch_24),
              tint = MaterialTheme.colorScheme.onSecondaryContainer,
              contentDescription = stringResource(R.string.SwitchCameraButton__switch_camera_direction),
              modifier = Modifier.size(24.dp)
            )
          }
        }
      }
'''
    return replace_once(text, old, new, "expanded swap-back and local camera buttons")



patched_lock = patch_lock_manager(read(LOCK_MANAGER))
patched_manager = patch_signal_call_manager(read(SIGNAL_CALL_MANAGER))
patched_audio = patch_signal_audio_manager(read(SIGNAL_AUDIO_MANAGER))
patched_active = patch_active_call_manager(read(ACTIVE_CALL_MANAGER))
patched_mediator = patch_compose_mediator(read(COMPOSE_MEDIATOR))
patched_call_screen = patch_call_screen(read(CALL_SCREEN))
patched_remote_pip = patch_remote_renderer(read(REMOTE_PIP))

# Call audio revision 2. Resolve every anchor before writing any file.
CONTROLS = ROOT / "app/src/main/java/org/thoughtcrime/securesms/components/webrtc/v2/CallControls.kt"
NOTICE = ROOT / "app/src/main/java/org/thoughtcrime/securesms/components/webrtc/v2/CallControlsChange.kt"
MENU = ROOT / "app/src/main/java/org/thoughtcrime/securesms/components/webrtc/v2/AdditionalActionsPopup.kt"
API31 = ROOT / "app/src/main/java/org/thoughtcrime/securesms/webrtc/audio/FullSignalAudioManagerApi31.kt"
STRINGS = ROOT / "app/src/main/res/values/strings.xml"

controls = replace_once(read(CONTROLS), "  modifier: Modifier = Modifier\n",
                        "  modifier: Modifier = Modifier,\n  onAudioRefresh: () -> Unit = {}\n", "refresh callback")
controls = replace_once(controls, "        ToggleMicButton(\n", """        val canRefresh = hasRecordAudioPermission && callControlsState.displayEndCallButton
        val gesture = remember(callScreenControlsListener, canRefresh) { MicRefreshGesture() }
        ToggleMicButton(
""", "gesture lifetime")
controls = replace_once(controls, "          onChange = callScreenControlsListener::onMicChanged", """          onChange = { enabled ->
            val refresh = canRefresh && gesture.tap(enabled, android.os.SystemClock.elapsedRealtime())
            callScreenControlsListener.onMicChanged(enabled)
            if (refresh) {
              onAudioRefresh()
            }
          }""", "two local mute and unmute cycles")
controls = controls.rstrip() + """

// Only observe local button requests. Do not synthesize or delay microphone changes.
private class MicRefreshGesture {
  private var taps = 0
  private var startedAt = 0L
  private var lastTap = 0L

  fun tap(enabled: Boolean, now: Long): Boolean {
    if (now - lastTap > 600L || now - startedAt > 1500L || enabled != (taps % 2 == 1)) {
      taps = 0
    }
    if (taps == 0) {
      if (enabled) return false
      startedAt = now
    }

    lastTap = now
    taps++
    if (taps < 4) return false
    taps = 0
    return true
  }
}
"""

notice = replace_once(read(NOTICE), """  Row(
    horizontalArrangement = spacedBy(8.dp),""", """  CallStateUpdatePopup(callControlsChange.iconRes, callControlsChange.stringRes, modifier)
}

@Composable
fun CallStateUpdatePopup(
  @DrawableRes iconRes: Int?,
  @StringRes stringRes: Int,
  modifier: Modifier = Modifier
) {
  Row(
    horizontalArrangement = spacedBy(8.dp),""", "reuse Signal popup")
notice = notice.replace("if (callControlsChange.iconRes != null)", "if (iconRes != null)").replace("id = callControlsChange.", "id = ")
patched_call_screen = replace_once(patched_call_screen, "  val additionalActionsPopupState = ", """  var refreshingAudio by remember(callScreenController) { mutableStateOf(false) }
  if (refreshingAudio) {
    LaunchedEffect(Unit) {
      delay(2.seconds)
      refreshingAudio = false
    }
  }

  val additionalActionsPopupState = """, "notice lifetime")
patched_call_screen = replace_once(patched_call_screen, "              audioOutputPickerController = callScreenController.audioOutputPickerController,", """              audioOutputPickerController = callScreenController.audioOutputPickerController,
              onAudioRefresh = {
                if (callControlsState.displayEndCallButton && !refreshingAudio) {
                  org.thoughtcrime.securesms.webrtc.audio.HqCallGainBridge.refresh()
                  refreshingAudio = true
                }
              },""", "gesture refresh")
patched_call_screen = replace_once(patched_call_screen, """        AnimatedCallStateUpdate(
          callControlsChange = callScreenState.callControlsChange,
          modifier = Modifier
            .align(Alignment.BottomCenter)
            .padding(bottom = 20.dp)
        )""", """        androidx.compose.foundation.layout.Column(
          horizontalAlignment = Alignment.CenterHorizontally,
          modifier = Modifier
            .align(Alignment.BottomCenter)
            .padding(bottom = 20.dp)
        ) {
          if (refreshingAudio) {
            CallStateUpdatePopup(
              iconRes = R.drawable.symbol_switch_24,
              stringRes = R.string.CallOverflowPopupWindow__refreshing_audio,
              modifier = Modifier.padding(bottom = 8.dp)
            )
          }
          AnimatedCallStateUpdate(callControlsChange = callScreenState.callControlsChange)
        }""", "stack status above normal mute message")
strings = replace_once(read(STRINGS), '</resources>', '''    <string name="CallOverflowPopupWindow__refreshing_audio">Refreshing call audio…</string>
</resources>''', "audio notices")

# Only publish booleans. A Compose observer must not retain a call manager or a device.
patched_audio = replace_once(patched_audio, "  protected var hqBluetoothAudioEnabled = false\n", """  protected var hqBluetoothAudioEnabled = false
    set(value) {
      field = value
      hqState.value = value
    }

  private val hqState = kotlinx.coroutines.flow.MutableStateFlow(false)
  val hqEnabledState: kotlinx.coroutines.flow.StateFlow<Boolean> = hqState
""", "publish confirmed HQ state")
for indent in ("          ", "      "):
    stop_route = indent + "HqCallGainBridge.setRoute(context, AudioDevice.NONE)\n"
    patched_audio = replace_once(patched_audio, "\n" + stop_route, "\n" + indent + "hqBluetoothAudioEnabled = false\n" + stop_route, "clear HQ at call end")
patched_active = replace_once(patched_active, """    @JvmStatic
    fun supportsHighQualityBluetoothAudio(): Boolean {
      val manager = activeCallManager?.signalAudioManager
      return manager != null && manager !is TelecomAudioManager
    }""", """    private val currentHq = kotlinx.coroutines.flow.MutableStateFlow<kotlinx.coroutines.flow.StateFlow<Boolean>?>(null)
    val hqControl: kotlinx.coroutines.flow.StateFlow<kotlinx.coroutines.flow.StateFlow<Boolean>?> = currentHq""", "live manager support")
patched_active = replace_once(patched_active, "  private var signalAudioManager: SignalAudioManager? = null\n", """  private var signalAudioManager: SignalAudioManager? = null
    set(value) {
      field = value
      currentHq.value = value?.hqEnabledState
    }

""", "manager lifecycle")
patched_call_screen = replace_once(patched_call_screen, """  val showHqBluetooth = callControlsState.audioOutput == WebRtcAudioOutput.BLUETOOTH_HEADSET &&
    org.thoughtcrime.securesms.service.webrtc.ActiveCallManager.supportsHighQualityBluetoothAudio()""", """  val showHqBluetooth = callControlsState.audioOutput == WebRtcAudioOutput.BLUETOOTH_HEADSET""", "let the popup resolve live support")
api31 = replace_once(read(API31), "      val bluetoothDevice = (userSelectedAudioDevice ?: androidAudioManager.communicationDevice)", "      val bluetoothDevice = androidAudioManager.communicationDevice", "recheck actual route on enable")
menu = replace_once(read(MENU), """    if (displayHighQualityBluetoothToggle) {
      CallScreenMenuToggle(
        title = stringResource(R.string.CallOverflowPopupWindow__high_quality_bluetooth_audio),
        checked = isHighQualityBluetoothAudioEnabled,
        onCheckedChange = onHighQualityBluetoothAudioClick
      )
    }""", """    BluetoothQualityControl(
      reportedBluetooth = displayHighQualityBluetoothToggle,
      onChange = onHighQualityBluetoothAudioClick
    )""", "independent Bluetooth checks")
menu = replace_once(menu, "      isHighQualityBluetoothAudioEnabled = state.isHighQualityBluetoothAudioEnabled,\n", "", "drop cached HQ menu value")
menu = replace_once(menu, "  isHighQualityBluetoothAudioEnabled: Boolean = false,\n", "", "drop cached HQ parameter")
marker = "@Composable\nprivate fun HqCallGainSlider()"
menu = replace_once(menu, marker, """@Composable
private fun BluetoothQualityControl(
  reportedBluetooth: Boolean,
  onChange: (Boolean) -> Unit
) {
  val control by org.thoughtcrime.securesms.service.webrtc.ActiveCallManager.hqControl.collectAsState()
  val confirmed = control ?: return
  val enabled by confirmed.collectAsState()
  val route by HqCallGainBridge.route.collectAsState()
  val reported = reportedBluetooth || route == org.thoughtcrime.securesms.webrtc.audio.SignalAudioManager.AudioDevice.BLUETOOTH
  val modern = android.os.Build.VERSION.SDK_INT >= 31
  val deviceType = if (android.os.Build.VERSION.SDK_INT >= 31) currentCallDeviceType() else null
  val classic = deviceType == android.media.AudioDeviceInfo.TYPE_BLUETOOTH_SCO
  if (enabled || classic || (!modern && reported)) {
    CallScreenMenuToggle(
      title = stringResource(R.string.CallOverflowPopupWindow__high_quality_bluetooth_audio),
      checked = enabled,
      onCheckedChange = onChange
    )
  }
}

@androidx.annotation.RequiresApi(31)
@Composable
private fun currentCallDeviceType(): Int? {
  val context = LocalContext.current
  val manager = remember(context) { context.getSystemService(android.media.AudioManager::class.java) }
  var type by remember(manager) { mutableStateOf<Int?>(null) }
  androidx.compose.runtime.DisposableEffect(manager) {
    val listener = android.media.AudioManager.OnCommunicationDeviceChangedListener { device ->
      type = device?.type
    }
    var registered = false
    try {
      if (manager != null) {
        manager.addOnCommunicationDeviceChangedListener(context.mainExecutor, listener)
        registered = true
        type = manager.communicationDevice?.type
      }
    } catch (_: SecurityException) {
      type = null
    }
    onDispose {
      if (registered) manager?.removeOnCommunicationDeviceChangedListener(listener)
    }
  }
  return type
}

""" + marker, "popup-scoped device listener")

# R9: keep the original Telecom selection. Only an explicit HQ request on an
# established classic headset route can start a one-way local audio handoff.
CONTROLLER = ROOT / "app/src/main/java/org/thoughtcrime/securesms/service/webrtc/TelecomCallController.kt"
TELECOM = ROOT / "app/src/main/java/org/thoughtcrime/securesms/service/webrtc/AndroidTelecomUtil.kt"
SYSTEM_AUDIO = ROOT / "app/src/main/java/org/thoughtcrime/securesms/webrtc/audio/TelecomAudioManager.kt"
PROCESSOR = ROOT / "app/src/main/java/org/thoughtcrime/securesms/service/webrtc/WebRtcActionProcessor.java"

system_audio = replace_once(read(SYSTEM_AUDIO), "  override fun start() {", """  override fun setHighQualityBluetoothAudio(enabled: Boolean) {
    if (!enabled || state != State.RUNNING) return
    val device = bluetoothCommunicationDevice ?: return
    if (device.type == AudioDeviceInfo.TYPE_BLUETOOTH_SCO) {
      org.thoughtcrime.securesms.dependencies.AppDependencies.signalCallManager.requestHqAudio(device.id)
    }
  }

  override fun start() {""", "only request HQ from active Telecom audio")

controller = replace_once(read(CONTROLLER), "  data class Disconnect(val cause: Int) : TelecomCommand()", """  data class Disconnect(val cause: Int) : TelecomCommand()
  data class ReleaseForHq(val deviceId: Int) : TelecomCommand()""", "serialized local release")
controller = replace_once(controller, "  fun disconnect(cause: Int) {", """  @Volatile
  internal var releasedHqDeviceId: Int? = null
    private set

  internal fun requestHqAudio(deviceId: Int) {
    if (!disconnected && currentAudioDevice == SignalAudioManager.AudioDevice.BLUETOOTH) {
      commandChannel.trySend(TelecomCommand.ReleaseForHq(deviceId))
    }
  }

  fun disconnect(cause: Int) {""", "enqueue on the existing controller")
controller = replace_once(controller, "          is TelecomCommand.Disconnect -> {", """          is TelecomCommand.ReleaseForHq -> {
            if (Build.VERSION.SDK_INT < 31 || !activated || disconnected || currentAudioDevice != SignalAudioManager.AudioDevice.BLUETOOTH) continue
            val device = try {
              AppDependencies.androidCallAudioManager.communicationDevice
            } catch (_: SecurityException) {
              null
            } ?: continue
            if (device.id != command.deviceId || device.type != android.media.AudioDeviceInfo.TYPE_BLUETOOTH_SCO) continue

            // Do not call Signal hangup. Wait for the Telecom scope to finish
            // before the replacement manager requests focus or changes mode.
            val result = try {
              disconnect(DisconnectCause(DisconnectCause.LOCAL))
            } catch (e: CancellationException) {
              throw e
            } catch (_: Exception) {
              // No confirmed release. Keep the existing command loop.
              continue
            }
            if (result is CallControlResult.Error && !disconnected) continue
            if (result is CallControlResult.Success && !disconnected) {
              releasedHqDeviceId = command.deviceId
              disconnected = true
            }
            break
          }
          is TelecomCommand.Disconnect -> {""", "check live device before releasing Telecom")

telecom = replace_once(read(TELECOM), "  private fun controllerFor(recipientId: RecipientId, callId: Long): TelecomCallController? {", """  @JvmStatic
  fun requestHqAudio(recipientId: RecipientId, callId: Long, deviceId: Int) {
    synchronized(controllers) {
      controllerFor(recipientId, callId)?.requestHqAudio(deviceId)
    }
  }

  private fun controllerFor(recipientId: RecipientId, callId: Long): TelecomCallController? {""", "address only the current call")
ended = '          is TelecomCallController.StartResult.Ended -> Log.i(TAG, "The $direction call controller scope ended normally for recipientId=$recipientId callId=$callId")'
telecom = replace_once(telecom, ended, """          is TelecomCallController.StartResult.Ended -> {
            controller.releasedHqDeviceId?.let { deviceId ->
              AppDependencies.signalCallManager.completeHqAudio(callId, deviceId)
            }
          }""", "complete only after normal Telecom teardown")

anchor = "  public void setTelecomApproved(long callId, @NonNull RecipientId recipientId) {"
patched_manager = replace_once(patched_manager, anchor, """  public void requestHqAudio(int deviceId) {
    process((s, p) -> p.requestHqAudio(s, deviceId));
  }

  public void completeHqAudio(long callId, int deviceId) {
    process((s, p) -> p.completeHqAudio(s, callId, deviceId));
  }

""" + anchor, "use the existing call state executor")

anchor = "  protected @NonNull WebRtcServiceState handleSetTelecomApproved(@NonNull WebRtcServiceState currentState, long callId, RecipientId recipientId) {"
processor = replace_once(read(PROCESSOR), anchor, """  final @NonNull WebRtcServiceState requestHqAudio(@NonNull WebRtcServiceState state, int deviceId) {
    RemotePeer peer = state.getCallInfoState().getActivePeer();
    if (peer != null && peer.getState() == CallState.CONNECTED && state.getCallSetupState(peer).usesTelecom()) {
      AndroidTelecomUtil.requestHqAudio(peer.getId(), peer.getCallId().longValue(), deviceId);
    }
    return state;
  }

  final @NonNull WebRtcServiceState completeHqAudio(@NonNull WebRtcServiceState state, long callId, int deviceId) {
    RemotePeer peer = state.getCallInfoState().getActivePeer();
    if (peer == null || peer.getCallId().longValue() != callId || peer.getState() != CallState.CONNECTED || !state.getCallSetupState(peer).usesTelecom()) {
      return state;
    }

    boolean video = state.getLocalDeviceState().getCameraState().isEnabled() || state.getLocalDeviceState().isScreenSharing();
    if (!ActiveCallManager.resumeHqAudio(deviceId, video)) {
      return state;
    }
    webRtcInteractor.setCallInProgressNotification(org.thoughtcrime.securesms.webrtc.CallNotificationBuilder.TYPE_ESTABLISHED, peer, video, false);
    return state.builder()
                .changeCallSetupState(new CallId(callId))
                .usesTelecom(false)
                .build();
  }

""" + anchor, "commit ownership on matching connected call only")

# Reuse Signal's serialized shutdown and replacement path; do not create a call.
anchor = "    @JvmStatic\n    fun sendAudioManagerCommand(context: Context, command: AudioManagerCommand) {"
patched_active = replace_once(patched_active, anchor, """    @JvmStatic
    fun resumeHqAudio(deviceId: Int, video: Boolean): Boolean {
      return activeCallManagerLock.withLock {
        val active = activeCallManager ?: return@withLock false
        if (Build.VERSION.SDK_INT < 31 || active.signalAudioManager !is TelecomAudioManager) return@withLock false
        active.sendAudioCommand(AudioManagerCommand.Initialize(false), deviceId, video)
        true
      }
    }

""" + anchor, "replace only an existing Telecom owner")
patched_active = replace_once(patched_active, "  fun sendAudioCommand(audioCommand: AudioManagerCommand) {", """  fun sendAudioCommand(audioCommand: AudioManagerCommand) {
    sendAudioCommand(audioCommand, null, false)
  }

  private fun sendAudioCommand(audioCommand: AudioManagerCommand, resumeDeviceId: Int?, video: Boolean) {""", "reuse full manager initialization")
patched_active = replace_once(patched_active, "    signalAudioManager!!.handleCommand(audioCommand)", """    val manager = signalAudioManager!!
    if (Build.VERSION.SDK_INT >= 31 && resumeDeviceId != null && manager is org.thoughtcrime.securesms.webrtc.audio.FullSignalAudioManagerApi31) {
      manager.resumeHqAudio(resumeDeviceId, video)
    } else {
      manager.handleCommand(audioCommand)
    }""", "resume without normal ring or answer commands")
patched_active = replace_once(patched_active, "    this.usesTelecom = usesTelecom", """    val leftTelecom = this.usesTelecom && !usesTelecom
    this.usesTelecom = usesTelecom
    if (leftTelecom) {
      retryPstnCallAnsweredListener()
    }""", "resume cellular interruption monitoring")

api31 = replace_once(api31, "  override fun initialize() {", """  internal fun resumeHqAudio(deviceId: Int, video: Boolean) {
    handler.post {
      defaultAudioDevice = if (video || !androidAudioManager.hasEarpiece(context)) AudioDevice.SPEAKER_PHONE else AudioDevice.EARPIECE
      initializeAudio(deviceId)
    }
  }

  override fun initialize() {
    initializeAudio(null)
  }

  private fun initializeAudio(resumeDeviceId: Int?) {""", "silent audio initialization")
api31 = replace_once(api31, """      setMicrophoneMute(false)

      updateAudioDeviceState()""", """      if (resumeDeviceId == null) {
        setMicrophoneMute(false)
      } else {
        // RingRTC still owns the live mute flag. Do not touch it or play a connect tone.
        savedAudioMode = AudioManager.MODE_NORMAL
        val headset = androidAudioManager.availableCommunicationDevices.firstOrNull {
          it.id == resumeDeviceId && it.type == AudioDeviceInfo.TYPE_BLUETOOTH_SCO
        }
        if (headset != null) {
          hqBluetoothAudioEnabled = true
          highQualityBluetoothDeviceId = headset.id
          androidAudioManager.clearCommunicationDevice()
          setMode(AudioManager.MODE_NORMAL, "setHighQualityBluetoothAudio")
        } else {
          setMode(AudioManager.MODE_IN_COMMUNICATION, "start")
        }
      }

      updateAudioDeviceState()""", "recheck device after release and fall back if unplugged")
api31 = replace_once(api31, "      state = State.PREINITIALIZED", "      state = if (resumeDeviceId == null) State.PREINITIALIZED else State.RUNNING", "skip the second accept sequence")

write(SYSTEM_AUDIO, system_audio)
write(CONTROLLER, controller)
write(TELECOM, telecom)
write(PROCESSOR, processor)
write(CONTROLS, controls)
write(NOTICE, notice)
write(STRINGS, strings)
write(API31, api31)
write(MENU, menu)
write(LOCK_MANAGER, patched_lock)
write(SIGNAL_CALL_MANAGER, patched_manager)
write(SIGNAL_AUDIO_MANAGER, patched_audio)
write(ACTIVE_CALL_MANAGER, patched_active)
write(COMPOSE_MEDIATOR, patched_mediator)
write(CALL_SCREEN, patched_call_screen)
write(REMOTE_PIP, patched_remote_pip)

print("0010-preview-proximity-state-fix: proximity switch now reflects the effective LockManager setting")
print("0010-preview-proximity-state-fix: HQ Bluetooth switch now restores from the live SignalAudioManager state")
print("0010-preview-proximity-state-fix: PiP/UI recreation no longer causes visual-only temporary-toggle resets")
print("0010-preview-proximity-state-fix: 1:1 maximize now fully swaps main and small video views")
print("0010-preview-proximity-state-fix: remote preview expands with swap-back and local camera controls")

