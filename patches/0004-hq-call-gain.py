#!/usr/bin/env python3
"""Add the lightweight HQ-Bluetooth call gain slider experiment.

This patch is intentionally layered on top of the production v18 patch set:
  0001-hq-bluetooth.py
  0002-proximity-toggle.py
  0003-video-phone-speaker.py

Runtime design:
- no PCM/sample processing loop
- WebRTC's Android AudioTrack is registered once when playout starts
- 0..100% uses AudioTrack's per-track linear gain
- >100% uses any direct AudioTrack gain first, then Android LoudnessEnhancer
  for only the remaining gain on that AudioTrack's own audio session
- saved value is a tiny local SharedPreferences integer

The patch is strict: if the final v18-generated source shape is not present,
it aborts instead of guessing.
"""
from __future__ import annotations

import re
import sys
from pathlib import Path

ROOT = Path(sys.argv[1] if len(sys.argv) > 1 else ".").resolve()
POPUP = ROOT / "app/src/main/java/org/thoughtcrime/securesms/components/webrtc/v2/AdditionalActionsPopup.kt"
AUDIO = ROOT / "app/src/main/java/org/thoughtcrime/securesms/webrtc/audio/SignalAudioManager.kt"
AUDIO31 = ROOT / "app/src/main/java/org/thoughtcrime/securesms/webrtc/audio/FullSignalAudioManagerApi31.kt"
BRIDGE = ROOT / "app/src/main/java/org/thoughtcrime/securesms/webrtc/audio/HqCallGainBridge.kt"


def die(message: str) -> None:
    raise RuntimeError(f"0004-hq-call-gain: {message}")


def read(path: Path) -> str:
    if not path.exists():
        die(f"missing expected Signal source file: {path}")
    return path.read_text(encoding="utf-8")


def write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def replace_once(text: str, old: str, new: str, label: str) -> str:
    count = text.count(old)
    if count != 1:
        die(f"{label}: expected exactly one match, found {count}")
    return text.replace(old, new, 1)


def add_imports(text: str, imports: list[str]) -> str:
    lines = text.splitlines()
    import_indexes = [i for i, line in enumerate(lines) if line.startswith("import ")]
    if not import_indexes:
        die("AdditionalActionsPopup.kt: import block not found")

    start = import_indexes[0]
    end = import_indexes[-1] + 1
    current = {line for line in lines[start:end] if line.startswith("import ")}
    current |= {f"import {item}" for item in imports}

    def import_order(line: str) -> tuple[int, str]:
        path = line.removeprefix("import ")
        if " as " in path:
            return (4, path)
        if path.startswith("java."):
            return (1, path)
        if path.startswith("javax."):
            return (2, path)
        if path.startswith("kotlin."):
            return (3, path)
        return (0, path)

    lines[start:end] = sorted(current, key=import_order)
    return "\n".join(lines) + "\n"


def patch_popup(text: str) -> str:
    if "isHighQualityBluetoothAudioEnabled" not in text or "isProximitySensorEnabled" not in text:
        die("AdditionalActionsPopup.kt does not look like production patches 0001+0002 were applied")
    if "HqCallGainSlider" in text or "HqCallGainBridge" in text:
        die("AdditionalActionsPopup.kt already appears to contain the gain experiment")

    text = add_imports(
        text,
        [
            "androidx.compose.foundation.rememberScrollState",
            "androidx.compose.foundation.verticalScroll",
            "androidx.compose.runtime.collectAsState",
            "androidx.compose.material3.Slider",
            "androidx.compose.runtime.getValue",
            "androidx.compose.runtime.mutableIntStateOf",
            "androidx.compose.runtime.remember",
            "androidx.compose.runtime.setValue",
            "androidx.compose.ui.platform.LocalContext",
            "kotlin.math.roundToInt",
            "org.thoughtcrime.securesms.webrtc.audio.HqCallGainBridge",
        ],
    )

    old_hq_block = '''    if (displayHighQualityBluetoothToggle) {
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
'''
    new_hq_block = '''    if (displayHighQualityBluetoothToggle) {
      CallScreenMenuToggle(
        title = stringResource(R.string.CallOverflowPopupWindow__high_quality_bluetooth_audio),
        checked = isHighQualityBluetoothAudioEnabled,
        onCheckedChange = onHighQualityBluetoothAudioClick
      )
    }
    HqCallGainSlider()
    CallScreenMenuToggle(
      title = stringResource(R.string.CallOverflowPopupWindow__proximity_sensor),
      checked = isProximitySensorEnabled,
      onCheckedChange = onProximitySensorClick
    )
'''
    text = replace_once(text, old_hq_block, new_hq_block, "HQ/proximity menu block")

    text = replace_once(text, "      .width(IntrinsicSize.Max)\n",
                        "      .width(IntrinsicSize.Max)\n      .verticalScroll(rememberScrollState())\n",
                        "keep long call menu accessible")
    marker = "@Composable\nprivate fun CallScreenMenuToggle(\n"
    slider = '''@Composable
private fun HqCallGainSlider() {
  val context = LocalContext.current
  val route by HqCallGainBridge.route.collectAsState()
  val output = route ?: return
  var gainPercent by remember(context, output) {
    mutableIntStateOf(HqCallGainBridge.getSavedGainPercent(context, output))
  }

  Text(
    text = stringResource(R.string.CallOverflowPopupWindow__call_volume),
    style = MaterialTheme.typography.bodyMedium,
    modifier = Modifier.padding(horizontal = 16.dp, vertical = 4.dp)
  )
  Row(
    horizontalArrangement = spacedBy(12.dp),
    verticalAlignment = Alignment.CenterVertically,
    modifier = Modifier
      .fillMaxWidth()
      .padding(horizontal = 16.dp, vertical = 6.dp)
  ) {
    Slider(
      value = gainPercent.toFloat(),
      onValueChange = { value ->
        val snapped = ((value / 5f).roundToInt() * 5).coerceIn(0, 200)
        if (snapped != gainPercent) {
          gainPercent = snapped
          HqCallGainBridge.previewGainPercent(output, snapped)
        }
      },
      onValueChangeFinished = {
        HqCallGainBridge.saveGainPercent(context, output, gainPercent)
      },
      valueRange = 0f..200f,
      steps = 39,
      modifier = Modifier.weight(1f)
    )
    Text(
      text = "$gainPercent%",
      style = MaterialTheme.typography.bodyMedium,
      color = MaterialTheme.colorScheme.onSurface
    )
  }
}

@Composable
private fun CallScreenMenuToggle(
'''
    text = replace_once(text, marker, slider, "CallScreenMenuToggle insertion point")
    return text


BRIDGE_SOURCE = r'''/*
 * SPDX-License-Identifier: AGPL-3.0-only
 */

package org.thoughtcrime.securesms.webrtc.audio

import android.content.Context
import android.media.AudioTrack
import android.media.audiofx.LoudnessEnhancer
import kotlin.math.log10
import kotlin.math.roundToInt

/**
 * Process-local controller for the HQ Bluetooth receive gain experiment.
 *
 * There is deliberately no PCM processing loop here. WebRTC registers its Android AudioTrack
 * once at playout start. Slider/HQ-state changes update that track directly.
 */
object HqCallGainBridge {
  private const val PREFS_NAME = "hq_call_gain"
  private const val PREF_GAIN_PERCENT = "gain_percent"
  private const val DEFAULT_GAIN_PERCENT = 100
  private const val MIN_GAIN_PERCENT = 0
  private const val MAX_GAIN_PERCENT = 200

  private val lock = Any()

  private var hqEnabled = false
  private var desiredGainPercent = DEFAULT_GAIN_PERCENT
  private var currentTrack: AudioTrack? = null
  private var enhancer: LoudnessEnhancer? = null
  private var enhancerSessionId = -1
  private var failedEnhancerSessionId = -1

  @JvmStatic
  fun getSavedGainPercent(context: Context): Int {
    val stored = context.getSharedPreferences(PREFS_NAME, Context.MODE_PRIVATE)
      .getInt(PREF_GAIN_PERCENT, DEFAULT_GAIN_PERCENT)
    return snap(stored)
  }

  @JvmStatic
  fun setHqEnabled(context: Context, enabled: Boolean) {
    synchronized(lock) {
      hqEnabled = enabled
      desiredGainPercent = if (enabled) getSavedGainPercent(context) else DEFAULT_GAIN_PERCENT
      applyGainLocked()
    }
  }

  @JvmStatic
  fun previewGainPercent(percent: Int) {
    synchronized(lock) {
      desiredGainPercent = snap(percent)
      if (hqEnabled) {
        applyGainLocked()
      }
    }
  }

  @JvmStatic
  fun saveGainPercent(context: Context, percent: Int) {
    val snapped = snap(percent)
    context.getSharedPreferences(PREFS_NAME, Context.MODE_PRIVATE)
      .edit()
      .putInt(PREF_GAIN_PERCENT, snapped)
      .apply()
    previewGainPercent(snapped)
  }

  /** Called by the tiny RingRTC/WebRTC bytecode hook immediately before AudioTrack.play(). */
  @JvmStatic
  fun registerAudioTrack(track: AudioTrack) {
    synchronized(lock) {
      if (currentTrack !== track) {
        resetCurrentTrackLocked()
        currentTrack = track
        failedEnhancerSessionId = -1
      }
      applyGainLocked()
    }
  }

  /** Called by the hook immediately before WebRTC stops that same AudioTrack. */
  @JvmStatic
  fun unregisterAudioTrack(track: AudioTrack) {
    synchronized(lock) {
      if (currentTrack === track) {
        resetCurrentTrackLocked()
        currentTrack = null
        failedEnhancerSessionId = -1
      }
    }
  }

  private fun applyGainLocked() {
    val track = currentTrack ?: return
    val percent = if (hqEnabled) desiredGainPercent else DEFAULT_GAIN_PERCENT
    val requestedLinearGain = percent / 100f

    if (requestedLinearGain <= 1f) {
      releaseEnhancerLocked()
      setTrackGain(track, requestedLinearGain)
      return
    }

    // Some Android implementations expose direct per-track gain above unity. Use that first.
    // Any remainder is handled by the session-scoped LoudnessEnhancer.
    val directMax = AudioTrack.getMaxVolume().coerceAtLeast(1f)
    val directGain = requestedLinearGain.coerceAtMost(directMax)
    setTrackGain(track, directGain)

    val remainingGain = requestedLinearGain / directGain
    if (remainingGain <= 1.0001f) {
      releaseEnhancerLocked()
      return
    }

    val effect = getOrCreateEnhancerLocked(track) ?: return
    val targetGainMb = (2000.0 * log10(remainingGain.toDouble()))
      .roundToInt()
      .coerceAtLeast(0)

    try {
      effect.setTargetGain(targetGainMb)
      effect.setEnabled(true)
    } catch (_: RuntimeException) {
      releaseEnhancerLocked()
      failedEnhancerSessionId = track.audioSessionId
    }
  }

  private fun getOrCreateEnhancerLocked(track: AudioTrack): LoudnessEnhancer? {
    val sessionId = track.audioSessionId
    if (failedEnhancerSessionId == sessionId) {
      return null
    }
    if (enhancer != null && enhancerSessionId == sessionId) {
      return enhancer
    }

    releaseEnhancerLocked()
    return try {
      LoudnessEnhancer(sessionId).also {
        enhancer = it
        enhancerSessionId = sessionId
      }
    } catch (_: RuntimeException) {
      failedEnhancerSessionId = sessionId
      null
    }
  }

  private fun setTrackGain(track: AudioTrack, gain: Float) {
    track.setVolume(gain)
  }

  private fun resetCurrentTrackLocked() {
    releaseEnhancerLocked()
    currentTrack?.let { track ->
      try {
        track.setVolume(1f)
      } catch (_: RuntimeException) {
      }
    }
  }

  private fun releaseEnhancerLocked() {
    enhancer?.let { effect ->
      try {
        effect.setEnabled(false)
      } catch (_: RuntimeException) {
      }
      try {
        effect.release()
      } catch (_: RuntimeException) {
      }
    }
    enhancer = null
    enhancerSessionId = -1
  }

  private fun snap(percent: Int): Int {
    val clamped = percent.coerceIn(MIN_GAIN_PERCENT, MAX_GAIN_PERCENT)
    return (((clamped + 2) / 5) * 5).coerceIn(MIN_GAIN_PERCENT, MAX_GAIN_PERCENT)
  }
}
'''

if BRIDGE.exists():
    die(f"bridge file already exists: {BRIDGE}")

# Validate every source transformation before writing anything. If any strict
# anchor changed upstream, this leaves the checkout untouched.
patched_popup = patch_popup(read(POPUP))
manager = ROOT / "app/src/main/java/org/thoughtcrime/securesms/service/webrtc/SignalCallManager.java"
anchor = "    process((s, p) -> p.handleAudioDeviceChanged(s, activeDevice, availableDevices));"
updated = replace_once(read(manager), anchor,
    "    org.thoughtcrime.securesms.webrtc.audio.HqCallGainBridge.setRoute(context, activeDevice);\n" + anchor,
    "shared Telecom and full manager route")
strings = ROOT / "app/src/main/res/values/strings.xml"
labels = replace_once(read(strings), "</resources>", """    <string name="CallOverflowPopupWindow__call_volume">Call volume</string>
    <string name="CallOverflowPopupWindow__refresh_audio">Refresh call audio</string>
</resources>""", "call audio labels")
audio = replace_once(read(AUDIO), "        is AudioManagerCommand.Stop -> stop(command.playDisconnect)",
    """        is AudioManagerCommand.Stop -> {
          HqCallGainBridge.setRoute(context, AudioDevice.NONE)
          stop(command.playDisconnect)
        }""", "reset on stop")
audio = replace_once(audio, "      stop(false)\n", "      HqCallGainBridge.setRoute(context, AudioDevice.NONE)\n      stop(false)\n", "reset on shutdown")
write(POPUP, patched_popup)
write(manager, updated)
write(strings, labels)
write(AUDIO, audio)
write(BRIDGE, BRIDGE_SOURCE)
