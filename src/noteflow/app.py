        self.records[self.selected_index]["pitch"] = max(21, min(108, pitch))
        self.records[self.selected_index]["duration"] = max(50, duration)
        if self.records[self.selected_index].get("end") is not None:
            self.records[self.selected_index]["end"] = self.records[self.selected_index]["start"] + self.records[self.selected_index]["duration"]
        self._prune_invalid_ties()
        self._resize_for_content()
        self.note_selected.emit(self.selected_index, dict(self.records[self.selected_index]))
        self.update()

    def delete_selected_note(self) -> None:
        if self.selected_index is None or not 0 <= self.selected_index < len(self.records):
            return
        deleted = self.selected_index
        del self.records[deleted]
        adjusted = []
        for first, second in self.ties:
            if deleted in (first, second):
                continue
            adjusted.append([first - (first > deleted), second - (second > deleted)])
        self.ties = adjusted
        if self.pending_tie_start is not None:
            if self.pending_tie_start == deleted:
                self.pending_tie_start = None
            elif self.pending_tie_start > deleted:
                self.pending_tie_start -= 1
        self.selected_index = None
        self._resize_for_content()
        self.note_selected.emit(-1, {})
        self.update()

    def start_tie(self) -> bool:
        if self.selected_index is None or not 0 <= self.selected_index < len(self.records):
            return False
        self.pending_tie_start = self.selected_index
        return True

    def finish_tie(self) -> tuple[bool, str]:
        first = self.pending_tie_start
        second = self.selected_index
        if first is None:
            return False, "Select the first note, then choose Start tie."
        if second is None or not 0 <= second < len(self.records):
            return False, "Select the next note to complete the tie."
        if first == second:
            return False, "Choose a different note to complete the tie."
        a, b = self.records[first], self.records[second]
        if int(a["pitch"]) != int(b["pitch"]):
            return False, "A tie must connect notes of exactly the same pitch."
        if int(b["start"]) <= int(a["start"]):
            return False, "The second note must occur after the first note."
        if [first, second] in self.ties:
            self.pending_tie_start = None
            return False, "Those notes are already tied."
        if any(existing_first == first for existing_first, _ in self.ties):
            return False, "The first note already has an outgoing tie."
        if any(existing_second == second for _, existing_second in self.ties):
            return False, "The second note already has an incoming tie."
        self.ties.append([first, second])
        self.pending_tie_start = None
        self.update()
        return True, "Tie added."

    def cancel_tie(self) -> None:
        self.pending_tie_start = None

    def remove_tie_for_selected_note(self) -> bool:
        if self.selected_index is None:
            return False
        before = len(self.ties)
        self.ties = [pair for pair in self.ties if self.selected_index not in pair]
        if self.pending_tie_start == self.selected_index:
            self.pending_tie_start = None
        changed = len(self.ties) != before
        if changed:
            self.update()
        return changed

    def _prune_invalid_ties(self) -> None:
        self.ties = [
            [first, second] for first, second in self.ties
            if 0 <= first < len(self.records)
            and 0 <= second < len(self.records)
            and int(self.records[first]["pitch"]) == int(self.records[second]["pitch"])
            and int(self.records[second]["start"]) > int(self.records[first]["start"])
        ]

    def paintEvent(self, _event) -> None:
        p = QPainter(self); p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.fillRect(self.rect(), Qt.GlobalColor.black)
        white = QPen(Qt.GlobalColor.white, 1.35)
        p.setPen(white); p.setFont(QFont("Segoe UI", 10))
        left, treble_top, bass_top, gap = 95, 70, 220, 12
        # Each fixed-width region is a separate landscape score page in the horizontal workspace.
        page_count = max(1, (self.width() + self.PAGE_WIDTH - 1) // self.PAGE_WIDTH)
        for page in range(page_count):
            page_left = page * self.PAGE_WIDTH
            page_right = page_left + self.PAGE_WIDTH
            if page:
                p.setPen(QPen(Qt.GlobalColor.darkGray, 1.2))
                p.drawLine(page_left, 12, page_left, 395)
            p.setPen(white)
            p.setFont(QFont("Segoe UI", 9))
            p.drawText(page_left + 22, 24, f"NOTEFLOW  /  PAGE {page + 1}  /  {self.time_signature}")
            p.setPen(white)
            for top in (treble_top, bass_top):
                for i in range(5):
                    y = top + i * gap
                    p.drawLine(page_left + left, y, page_right - 35, y)
        p.setFont(QFont("Segoe UI Symbol", 34))
        p.drawText(28, treble_top + 42, "𝄞"); p.drawText(28, bass_top + 42, "𝄢")
        p.setFont(QFont("Segoe UI", 9)); p.drawText(26, 355, "PED.")
        # Tempo is quarter-notes per minute; convert the time signature to quarter-note beats per bar.
        beat_ms = 60000 / max(1, self.tempo_bpm)
        numerator, denominator = (int(part) for part in self.time_signature.split("/"))
        beats_per_bar = numerator * 4 / denominator
        measure_px = beat_ms * beats_per_bar / 1000 * self.pixels_per_second
        p.setPen(QPen(Qt.GlobalColor.white, 0.8))
        x = 145
        while x < self.width():
            # Keep barlines continuous across pages; page boundaries remain visually distinct.
            p.drawLine(int(x), treble_top, int(x), bass_top + 48)
            x += max(1, measure_px)
        # Subtle page edges and bottom labels make the page count explicit while scrolling.