// Start-up state of each SEM control board, as the control box sees it.
// After a restart of the box (firmware upload, reboot) the boards keep running: the box
// sends only status polls, then either adopts a board that is still running or marks it
// as power-cycled ("fresh"). A fresh board gets its start-up sequence only on Initialize
// (touch button, front-panel button, USB "init"), or at once with sys.auto_init = 1.
#pragma once
#include <Arduino.h>

enum BoardInit : uint8_t {
  BI_NOLINK,     // no reply yet: state unknown
  BI_FRESH,      // power-cycled (or never set up): waiting for Initialize
  BI_INIT,       // start-up sequence running
  BI_RUNNING     // adopted after a restart, or initialized
};

inline const char* boardInitName(BoardInit b) {
  static const char* n[] = { "no link", "needs init", "initializing", "running" };
  return n[b];
}
