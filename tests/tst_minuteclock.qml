// SPDX-FileCopyrightText: 2026 Mark Hellewell <aussieweather.sandlot200@passinbox.com>
//
// SPDX-License-Identifier: GPL-2.0-or-later

import QtQuick
import QtTest

import "../contents/ui"

TestCase {
    name: "AussieWeatherMinuteClock"

    Component {
        id: clockComponent
        MinuteClock {}
    }

    Component {
        id: modelComponent
        WeatherModel {}
    }

    // After a wake from sleep, now is still the time of the sleep until the
    // clock's timer fires: sync brings it up to the real time, and the
    // timer back onto the minute.
    function test_sync_catches_up_with_the_real_time() {
        var clock = createTemporaryObject(clockComponent, this,
                                          { now: new Date(Date.now() - 4 * 3600000) })
        var before = Date.now()
        clock.sync()
        verify(clock.now.getTime() >= before)
        verify(clock.now.getTime() <= Date.now())
        verify(clock._tick.running)
        verify(clock._tick.interval <= 60050)
    }

    // As main.qml wires them: a poll that lands while the clock trails the
    // real time (just after startup, or a wake) is not out of date.
    function test_a_poll_just_made_is_not_stale_once_synced() {
        var clock = createTemporaryObject(clockComponent, this,
                                          { now: new Date(Date.now() - 4 * 3600000) })
        var model = createTemporaryObject(modelComponent, this)
        model.now = Qt.binding(function() { return clock.now })
        model.lastSuccessMsChanged.connect(clock.sync)
        model.apply({ observations: { temp: 21.4 }, forecast: [] }, Date.now())
        verify(!model.isStale)
    }
}
