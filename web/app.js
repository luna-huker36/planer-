"use strict";

const $ = (selector) => document.querySelector(selector);
const form = $("#task-form");
const taskDialog = $("#task-dialog");
const deleteDialog = $("#delete-dialog");
const saveButton = form.querySelector('[type="submit"]');
const confirmButton = $('[data-action="confirm-delete"]');
const standalone = location.protocol === "file:";
const tg = window.Telegram?.WebApp;
const demoKey = "dien-za-dniom-demo-v1";
const themeKey = "apple-app-theme";
const systemScheme = matchMedia("(prefers-color-scheme: dark)");
const minutesPerDay = 24 * 60;
const defaultDuration = 30;
const telegramThemeStorage = tg?.initData && tg.isVersionAtLeast?.("9.0") ? tg.DeviceStorage : null;
const themeBackground = { light: "#f5f6fb", dark: "#10121b" };
const weekdays = ["Пн", "Вт", "Ср", "Чт", "Пт", "Сб", "Вс"];
const viewTitles = { day: "Мой день", inbox: "Входящие", upcoming: "Все планы", done: "Выполнено" };
const icon = (name) => `<svg aria-hidden="true"><use href="#i-${name}"/></svg>`;
const escapeHtml = (value) => String(value).replace(/[&<>"']/g, (letter) => ({
  "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;",
}[letter]));

const formatDay = (options) => new Intl.DateTimeFormat("ru-RU", { timeZone: "UTC", ...options });
const fullFormat = formatDay({ weekday: "long", day: "numeric", month: "long", year: "numeric" });
const withoutYear = formatDay({ weekday: "long", day: "numeric", month: "long" });
const weekdayFormat = formatDay({ weekday: "long" });
const shortFormat = formatDay({ day: "numeric", month: "short" });
const longFormat = formatDay({ day: "numeric", month: "long" });
const monthFormat = formatDay({ month: "long", year: "numeric" });

const fromDay = (value) => new Date(value + "T12:00:00Z");
const toDay = (date) => date.toISOString().slice(0, 10);
const shiftDay = (value, by) => {
  const date = fromDay(value);
  date.setUTCDate(date.getUTCDate() + by);
  return toDay(date);
};
const weekdayIndex = (value) => (fromDay(value).getUTCDay() + 6) % 7;
const firstDay = (value) => value.slice(0, 7) + "-01";
const shiftMonth = (value, by) => {
  const date = fromDay(firstDay(value));
  date.setUTCMonth(date.getUTCMonth() + by);
  return toDay(date);
};
const capitalize = (text) => text[0].toLocaleUpperCase("ru") + text.slice(1);
const localToday = () => {
  const date = new Date();
  return [date.getFullYear(), date.getMonth() + 1, date.getDate()]
    .map((part) => String(part).padStart(2, "0")).join("-");
};

const state = {
  today: localToday(),
  selected: localToday(),
  month: firstDay(localToday()),
  timezone: "",
  view: "day",
  tasks: [],
  ready: false,
  editId: null,
  revision: 0,
  fetchId: 0,
  activeWrites: 0,
};
const pendingTasks = new Set();
let toastTimer;
let demoStorage = null;
let demoMemory;
let chosenTheme = null;

function isTheme(value) {
  return value === "light" || value === "dark";
}

function applyTheme() {
  const telegramScheme = tg?.initData ? tg.colorScheme : null;
  const theme = chosenTheme ?? (isTheme(telegramScheme) ? telegramScheme : systemScheme.matches ? "dark" : "light");
  const background = themeBackground[theme];
  document.documentElement.dataset.theme = theme;
  $('meta[name="theme-color"]').setAttribute("content", background);
  for (const button of document.querySelectorAll("[data-theme-choice]")) {
    button.setAttribute("aria-pressed", String(button.dataset.themeChoice === theme));
  }
  if (!tg?.initData) return;
  if (tg.isVersionAtLeast?.("6.9")) tg.setHeaderColor?.(background);
  if (tg.isVersionAtLeast?.("6.1")) tg.setBackgroundColor?.(background);
  if (tg.isVersionAtLeast?.("7.10")) tg.setBottomBarColor?.(background);
}

function writeThemeLocally(theme) {
  try {
    localStorage.setItem(themeKey, theme);
  } catch {
    // The active theme still works if the browser blocks local storage.
  }
}

function setupTheme() {
  try {
    const saved = localStorage.getItem(themeKey);
    if (isTheme(saved)) chosenTheme = saved;
  } catch {
    // Follow the client scheme until the user makes a choice.
  }
  applyTheme();
  systemScheme.addEventListener?.("change", applyTheme);
  if (tg?.initData) tg.onEvent?.("themeChanged", applyTheme);

  // Telegram device storage also survives a change in the Mini App's tunnel URL.
  if (chosenTheme === null) {
    telegramThemeStorage?.getItem(themeKey, (error, saved) => {
      if (error || chosenTheme !== null || !isTheme(saved)) return;
      chosenTheme = saved;
      writeThemeLocally(saved);
      applyTheme();
    });
  }
}

function sampleTasks(today) {
  const examples = [
    { title: "Разобрать почту", notes: "Ответить на важные письма", day: today, time: "09:00", duration: 30, done: true },
    { title: "Подготовить план на неделю", notes: "Выбрать три главных дела", day: today, time: "11:00", duration: 45, priority: "high" },
    { title: "Сходить на тренировку", notes: "", day: today, time: "18:30", duration: 60 },
    { title: "Прочитать 20 страниц", notes: "", day: today, time: "" },
    { title: "Купить продукты", notes: "", day: shiftDay(today, 1), time: "19:00", duration: 30 },
    { title: "Записаться к парикмахеру", notes: "", day: "", time: "" },
    { title: "Обновить список книг", notes: "", day: shiftDay(today, 3), time: "" },
  ];
  return examples.map((task, index) => ({ id: index + 1, done: false, priority: "normal", ...task }));
}

function readDemo() {
  if (demoStorage) {
    const saved = demoStorage.getItem(demoKey);
    if (saved) return JSON.parse(saved);
  }
  return demoMemory;
}

function writeDemo(value) {
  if (demoStorage) demoStorage.setItem(demoKey, JSON.stringify(value));
  demoMemory = value;
}

async function api(path, { method = "GET", data } = {}) {
  if (standalone) {
    const saved = readDemo();
    if (method === "GET") return { tasks: saved.tasks, today: localToday(), timezone: "" };
    const next = { nextId: saved.nextId, tasks: [...saved.tasks] };
    let result;
    if (method === "POST") {
      result = { id: next.nextId++, ...data, done: false };
      next.tasks.push(result);
    } else {
      const id = Number(path.split("/")[3]);
      const index = next.tasks.findIndex((task) => task.id === id);
      if (index === -1) throw new Error("Задача уже удалена.");
      if (method === "DELETE") {
        next.tasks.splice(index, 1);
        result = { id };
      } else {
        result = { ...next.tasks[index], ...data };
        next.tasks[index] = result;
      }
    }
    writeDemo(next);
    return result;
  }
  const headers = {};
  if (tg?.initData) headers.Authorization = "TMA " + tg.initData;
  if (data) headers["Content-Type"] = "application/json";
  const response = await fetch(path, { method, headers, body: data ? JSON.stringify(data) : undefined, cache: "no-store" });
  const payload = await response.json();
  if (!response.ok) {
    const error = new Error(payload.error || "Не удалось выполнить действие.");
    error.status = response.status;
    throw error;
  }
  return payload;
}

async function saveChange(path, options) {
  state.activeWrites += 1;
  state.revision += 1;
  try {
    const result = await api(path, options);
    if (options.method === "DELETE") {
      state.tasks = state.tasks.filter((task) => task.id !== result.id);
    } else {
      const index = state.tasks.findIndex((task) => task.id === result.id);
      if (index === -1) state.tasks.push(result);
      else state.tasks[index] = result;
    }
    return result;
  } finally {
    state.activeWrites -= 1;
    state.revision += 1;
  }
}

async function refresh(silent = false) {
  if (state.activeWrites) return;
  const id = ++state.fetchId;
  const revision = state.revision;
  try {
    const snapshot = await api("/api/tasks");
    if (state.fetchId !== id || state.revision !== revision) return;
    const nextToday = snapshot.today;
    const unchanged = state.ready && state.today === nextToday && state.timezone === snapshot.timezone
      && JSON.stringify(state.tasks) === JSON.stringify(snapshot.tasks);
    if (!state.ready || (state.selected === state.today && state.today !== nextToday)) {
      state.selected = nextToday;
      state.month = firstDay(nextToday);
    }
    state.tasks = snapshot.tasks;
    state.today = nextToday;
    state.timezone = snapshot.timezone;
    state.ready = true;
    $("#message").hidden = true;
    if (!unchanged) render();
  } catch (error) {
    if (state.fetchId !== id || state.revision !== revision) return;
    if (error.status === 401 || !silent) {
      $("#message").hidden = false;
      $("#message-text").textContent = error.status === 401 ? error.message : "Не удалось загрузить задачи.";
    }
    if (error.status === 401 && state.ready) {
      state.ready = false;
      state.tasks = [];
    }
    if (!state.ready && !$("#message").hidden) render();
  }
}

function dateButton(day, className, text, dates) {
  const selected = state.view === "day" && day === state.selected;
  const today = day === state.today;
  const hasTasks = dates.has(day);
  const title = fullFormat.format(fromDay(day)) + (hasTasks ? ", есть задачи" : "");
  const number = fromDay(day).getUTCDate();
  return `<button type="button" class="${className}${today ? " is-today" : ""}${hasTasks ? " has-tasks" : ""}" data-date="${day}" aria-label="${title}" aria-pressed="${selected}"${today ? ' aria-current="date"' : ""}>
    ${text ? `<span>${text}</span><strong>${number}</strong>` : number}<i class="day-dot" aria-hidden="true"></i>
  </button>`;
}

function renderWeek(dates) {
  const start = shiftDay(state.selected, -weekdayIndex(state.selected));
  const end = shiftDay(start, 6);
  const startLabel = shortFormat.format(fromDay(start));
  const endLabel = shortFormat.format(fromDay(end));
  $("#week-range").textContent = start.slice(0, 7) === end.slice(0, 7)
    ? `${fromDay(start).getUTCDate()}–${endLabel}` : `${startLabel} – ${endLabel}`;
  $("#week-days").innerHTML = weekdays.map((label, i) => dateButton(shiftDay(start, i), "week-day", label, dates)).join("");
}

function renderCalendar(dates) {
  const offset = weekdayIndex(state.month);
  const days = fromDay(shiftDay(shiftMonth(state.month, 1), -1)).getUTCDate();
  $("#month-label").textContent = capitalize(monthFormat.format(fromDay(state.month)));
  const heads = weekdays.map((label) => `<span>${label}</span>`).join("");
  const padding = "<i></i>".repeat(offset);
  const buttons = Array.from({ length: days }, (_, i) => dateButton(shiftDay(state.month, i), "cal-day", "", dates)).join("");
  $("#calendar-days").innerHTML = heads + padding + buttons;
}

const compareTasks = (a, b) =>
  a.day.localeCompare(b.day) || (a.time || "99").localeCompare(b.time || "99")
  || Number(b.priority === "high") - Number(a.priority === "high") || a.id - b.id;

function timeMinutes(time) {
  const [hour, minute] = time.split(":").map(Number);
  return hour * 60 + minute;
}

function clockTime(minutes) {
  const withinDay = minutes % minutesPerDay;
  return [Math.floor(withinDay / 60), withinDay % 60].map((part) => String(part).padStart(2, "0")).join(":");
}

function endTime(minutes) {
  return clockTime(minutes) + (minutes >= minutesPerDay ? " +1 д." : "");
}

function printDuration(minutes) {
  return [minutes >= 60 ? `${Math.floor(minutes / 60)} ч` : "", minutes % 60 ? `${minutes % 60} мин` : ""].filter(Boolean).join(" ");
}

function scheduleForDay(tasks, day) {
  const previous = shiftDay(day, -1);
  const schedule = [];
  for (const task of tasks) {
    if (!task.time || (task.day !== day && task.day !== previous)) continue;
    const start = timeMinutes(task.time);
    const end = task.duration ? start + task.duration : null;
    if (task.day === day) schedule.push({ task, start, end });
    else if (end > minutesPerDay) schedule.push({ task, start: 0, end: end - minutesPerDay, continued: true });
  }
  return schedule.sort((a, b) => a.start - b.start);
}

function taskDates(tasks) {
  const dates = new Set();
  for (const task of tasks) {
    if (!task.day) continue;
    dates.add(task.day);
    if (task.duration && timeMinutes(task.time) + task.duration > minutesPerDay) {
      dates.add(shiftDay(task.day, 1));
    }
  }
  return dates;
}

function taskControls(task, { when = "", continued = false } = {}) {
  const busy = pendingTasks.has(task.id) ? " disabled" : "";
  const title = escapeHtml(task.title);
  const details = [continued ? "С прошлого дня" : "", task.notes].filter(Boolean).join(" · ");
  return `<button type="button" class="task-toggle" data-task-toggle="${task.id}" aria-label="Завершённость задачи «${title}»" aria-pressed="${task.done}"${busy}>
      <span class="check-box">${task.done ? icon("check") : ""}</span>
    </button>
    <button type="button" class="task-edit" data-task-edit="${task.id}" aria-label="Изменить задачу «${title}»"${busy}>
      <span class="task-main"><span class="task-title">${title}</span>${details ? `<span class="task-notes">${escapeHtml(details)}</span>` : ""}</span>
      ${task.priority === "high" ? `<span class="task-priority" title="Высокий приоритет">${icon("flag")}</span>` : ""}
      ${when ? `<span class="task-time">${icon("clock")}${when}</span>` : ""}
      <svg class="task-edit-mark" aria-hidden="true"><use href="#i-edit"/></svg>
    </button>`;
}

function taskRow(task) {
  const printDate = state.view === "done" && task.day ? shortFormat.format(fromDay(task.day)) : "";
  const time = task.duration ? `${task.time}–${endTime(timeMinutes(task.time) + task.duration)}` : task.time;
  const when = [printDate, time].filter(Boolean).join(" · ");
  const schedule = state.view === "inbox"
    ? `<button type="button" class="schedule-task" data-task-schedule="${task.id}" aria-label="Запланировать задачу «${escapeHtml(task.title)}»"${pendingTasks.has(task.id) ? " disabled" : ""}>${icon("today")}<span>В план</span></button>` : "";
  return `<li class="task${task.done ? " is-done" : ""}">${taskControls(task, { when })}${schedule}</li>`;
}

function renderSchedule(entries) {
  let busyUntil = null;
  let unknownAt = null;
  const rows = [];
  for (const { task, start, end, continued } of entries) {
    if (busyUntil !== null && unknownAt === null && start > busyUntil) {
      const available = start - busyUntil;
      rows.push(`<li class="timeline-gap"><span class="timeline-time">${clockTime(busyUntil)}</span><button type="button" class="gap-button" data-gap-start="${busyUntil}" data-gap-duration="${available}">${icon("add")}<span>Свободно ${printDuration(available)}</span></button></li>`);
    }
    const time = `<span class="timeline-time">${clockTime(start)}${end === null ? "" : `<small>до ${endTime(end)}</small>`}</span>`;
    rows.push(`<li class="timeline-entry${task.done ? " timeline-done" : ""}">${time}<div class="task panel${task.done ? " is-done" : ""}">${taskControls(task, { continued })}</div></li>`);
    // A timed task with no duration provides no known end for the next gap.
    if (end === null) unknownAt = start;
    else {
      if (unknownAt !== null && start > unknownAt) unknownAt = null;
      busyUntil = Math.max(busyUntil ?? 0, end);
    }
  }
  return `<ol class="timeline" aria-label="Задачи по времени">${rows.join("")}</ol>`;
}

function renderTasks(ordered, untimed, schedule) {
  const groups = [];
  let empty;
  const dayView = state.view === "day";
  if (dayView) {
    if (untimed.length) groups.push(["Без времени", untimed]);
    empty = ["На этот день пока ничего не запланировано.", "Добавь задачу или выбери другой день."];
  } else if (state.view === "inbox") {
    groups.push(["", ordered.filter((task) => !task.day && !task.done)]);
    empty = ["Входящие пусты.", "Сюда попадают задачи без даты."];
  } else if (state.view === "upcoming") {
    const byDay = new Map();
    for (const task of ordered) {
      if (!task.day || task.done) continue;
      if (!byDay.has(task.day)) byDay.set(task.day, []);
      byDay.get(task.day).push(task);
    }
    for (const [day, tasks] of byDay) {
      const format = day.slice(0, 4) === state.today.slice(0, 4) ? withoutYear : fullFormat;
      const date = capitalize(format.format(fromDay(day)));
      groups.push([day < state.today ? `${date} · прошедшая дата` : date, tasks]);
    }
    empty = ["Запланированных задач пока нет.", "Добавь задачу с датой, чтобы она появилась здесь."];
  } else {
    groups.push(["", ordered.filter((task) => task.done).reverse()]);
    empty = ["Выполненных задач пока нет.", "Завершённые дела появятся здесь."];
  }
  const count = groups.reduce((total, [, tasks]) => total + tasks.length, 0) + (dayView ? schedule.length : 0);
  $("#task-total").textContent = state.ready ? count : "";
  $("#task-total").hidden = !state.ready;
  $("#task-groups").setAttribute("aria-busy", String(!state.ready && $("#message").hidden));
  if (!state.ready) {
    $("#task-groups").innerHTML = '<div class="empty panel">Задачи появятся после подключения.</div>';
    return;
  }
  const lists = groups.filter(([, tasks]) => tasks.length).map(([label, tasks]) =>
    `<div class="task-group">${label ? `<h3>${escapeHtml(label)}</h3>` : ""}<ul class="task-list panel">${tasks.map(taskRow).join("")}</ul></div>`
  ).join("");
  const timeline = dayView && schedule.length ? renderSchedule(schedule) : "";
  $("#task-groups").innerHTML = count ? lists + timeline
    : `<div class="empty panel"><strong>${empty[0]}</strong><span>${empty[1]}</span>${state.view === "done" ? "" : '<br><button type="button" class="text-button" data-action="add">Добавить задачу</button>'}</div>`;
}

function render() {
  const inDay = state.view === "day";
  const ordered = [...state.tasks].sort(compareTasks);
  const untimed = ordered.filter((task) => task.day === state.selected && !task.time);
  const schedule = scheduleForDay(ordered, state.selected);
  const dayTasks = [...untimed, ...schedule.map((entry) => entry.task)];
  const dates = taskDates(ordered);
  const doneCount = dayTasks.filter((task) => task.done).length;
  const percent = dayTasks.length ? Math.round(100 * doneCount / dayTasks.length) : 0;
  const navCount = ordered.filter((task) => !task.day && !task.done).length;

  $("#page-title").textContent = viewTitles[state.view];
  $("#tasks-heading").textContent = inDay ? "Расписание" : "Задачи";
  $("#inbox-count").textContent = navCount;
  $("#inbox-count").hidden = navCount === 0;
  $("#hero").hidden = $("#week").hidden = !inDay;
  $("#zone-label").hidden = !state.timezone;
  $("#zone-label span").textContent = state.timezone;
  for (const button of document.querySelectorAll("[data-view]")) {
    if (button.dataset.view === state.view) button.setAttribute("aria-current", "page");
    else button.removeAttribute("aria-current");
  }
  for (const button of document.querySelectorAll('[data-action="add"]')) button.disabled = !state.ready;
  if (inDay) {
    const selectedDate = fromDay(state.selected);
    const weekday = weekdayFormat.format(selectedDate);
    const heroLabel = $("#hero-label");
    if (heroLabel) {
      heroLabel.textContent = state.selected === state.today ? `Сегодня, ${weekday}` : capitalize(weekday);
    }
    $("#hero-title").textContent = longFormat.format(selectedDate);
    const caption = dayTasks.length ? `Готово ${doneCount} из ${dayTasks.length}` : "Задач нет";
    const progress = $("#progress-track");
    progress.setAttribute("aria-valuenow", percent);
    progress.setAttribute("aria-valuetext", caption);
    progress.style.setProperty("--complete", percent + "%");
    $("#progress-value").textContent = percent + "%";
    $("#progress-caption").textContent = caption;
    renderWeek(dates);
  }
  renderCalendar(dates);
  renderTasks(ordered, untimed, schedule);
}

function selectDay(day) {
  state.selected = day;
  state.month = firstDay(day);
  state.view = "day";
  render();
}

function notify(text) {
  const toast = $("#toast");
  toast.textContent = text;
  toast.hidden = false;
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => { toast.hidden = true; }, 3500);
}

function formMessage(element, text = "") {
  element.textContent = text;
  element.hidden = !text;
}

function syncDurationField() {
  const fields = form.elements;
  fields.duration.disabled = !fields.time.value;
  $("#duration-field").hidden = fields.duration.disabled;
}

function openTask(task, initial = {}) {
  if (!state.ready) return;
  state.editId = task?.id ?? null;
  const fields = form.elements;
  form.reset();
  fields.title.value = task?.title ?? "";
  fields.notes.value = task?.notes ?? "";
  fields.day.value = initial.day ?? task?.day ?? (state.view === "day" ? state.selected : state.view === "upcoming" ? state.today : "");
  fields.time.value = initial.time ?? task?.time ?? "";
  fields.duration.value = initial.duration ?? task?.duration ?? "";
  fields.priority.value = task?.priority ?? "normal";
  syncDurationField();
  $("#dialog-heading").textContent = initial.scheduling ? "Запланировать задачу" : task ? "Изменить задачу" : "Новая задача";
  form.dataset.scheduling = String(Boolean(initial.scheduling));
  $('[data-action="delete"]').hidden = !task;
  formMessage($("#form-error"));
  taskDialog.showModal();
  if (!matchMedia("(pointer: coarse)").matches) (initial.scheduling ? fields.time : fields.title).focus();
}

function updateDurationOnTimeInput() {
  const fields = form.elements;
  const wasDisabled = fields.duration.disabled;
  syncDurationField();
  if (!fields.time.value) fields.duration.value = "";
  else if (wasDisabled) fields.duration.value = defaultDuration;
}

form.elements.time.addEventListener("input", updateDurationOnTimeInput);
form.elements.time.addEventListener("change", updateDurationOnTimeInput);

form.addEventListener("submit", async (event) => {
  event.preventDefault();
  if (saveButton.disabled) return;
  const data = Object.fromEntries(new FormData(form));
  data.title = data.title.trim();
  data.notes = data.notes.trim();
  const error = $("#form-error");
  if (!data.title) return formMessage(error, "Добавь название задачи.");
  if (data.time && !data.day) return formMessage(error, "Укажи дату для выбранного времени.");
  const scheduling = form.dataset.scheduling === "true";
  if (scheduling && !data.day) return formMessage(error, "Выбери день для задачи.");
  data.duration = data.time && data.duration ? Number(data.duration) : null;
  const id = state.editId;
  saveButton.disabled = true;
  $('[data-action="close"]').disabled = true;
  $('[data-action="delete"]').disabled = true;
  formMessage(error);
  try {
    const saved = await saveChange(id ? `/api/tasks/${id}` : "/api/tasks", { method: id ? "PATCH" : "POST", data });
    taskDialog.close();
    if (scheduling || state.view === "day" || (!id && state.view === "done") || (!id && state.view === "inbox" && saved.day)) {
      if (saved.day) selectDay(saved.day);
      else {
        state.view = "inbox";
        render();
      }
    } else {
      render();
    }
    notify(scheduling ? "Задача в плане" : id ? "Изменения сохранены" : "Задача добавлена");
  } catch (problem) {
    formMessage(error, problem.message || "Не удалось сохранить задачу.");
  } finally {
    saveButton.disabled = false;
    $('[data-action="close"]').disabled = false;
    $('[data-action="delete"]').disabled = false;
  }
});

async function toggleTask(id) {
  const task = state.tasks.find((entry) => entry.id === id);
  if (!task || pendingTasks.has(id)) return;
  pendingTasks.add(id);
  const selector = `[data-task-toggle="${id}"]`;
  $(selector).disabled = true;
  try {
    await saveChange(`/api/tasks/${id}/done`, { method: "PATCH", data: { done: !task.done } });
    notify(task.done ? "Задача снова активна" : "Задача выполнена");
  } catch (error) {
    notify(error.message || "Не удалось изменить статус.");
  } finally {
    pendingTasks.delete(id);
    render();
    ($(selector) || $('[data-action="add"]')).focus({ preventScroll: true });
  }
}

async function confirmDelete() {
  const error = $("#delete-error");
  const cancel = $('[data-action="cancel-delete"]');
  formMessage(error);
  confirmButton.disabled = cancel.disabled = true;
  try {
    await saveChange(`/api/tasks/${state.editId}`, { method: "DELETE" });
    deleteDialog.close();
    taskDialog.close();
    render();
    notify("Задача удалена");
  } catch (problem) {
    formMessage(error, problem.message || "Не удалось удалить задачу.");
  } finally {
    confirmButton.disabled = cancel.disabled = false;
  }
}

taskDialog.addEventListener("cancel", (event) => {
  if (saveButton.disabled) event.preventDefault();
});
deleteDialog.addEventListener("cancel", (event) => {
  if (confirmButton.disabled) event.preventDefault();
});

document.addEventListener("click", (event) => {
  const button = event.target.closest("button");
  if (!button) return;
  const { view, date, taskEdit, taskToggle, taskSchedule, gapStart, gapDuration, action, themeChoice } = button.dataset;
  if (isTheme(themeChoice)) {
    chosenTheme = themeChoice;
    writeThemeLocally(themeChoice);
    telegramThemeStorage?.setItem(themeKey, themeChoice);
    applyTheme();
    return;
  }
  if (view) {
    if (view === "day") selectDay(state.today);
    else {
      state.view = view;
      render();
    }
    window.scrollTo(0, 0);
    return;
  }
  if (date) {
    const dayClass = button.classList.contains("cal-day") ? "cal-day" : "week-day";
    selectDay(date);
    if (dayClass === "cal-day" && matchMedia("(max-width: 700px)").matches) {
      $("#tasks-heading").focus({ preventScroll: true });
      $(".tasks").scrollIntoView({ block: "start" });
    } else {
      $(`.${dayClass}[data-date="${date}"]`)?.focus({ preventScroll: true });
    }
    return;
  }
  if (gapStart !== undefined) {
    openTask(undefined, { day: state.selected, time: clockTime(Number(gapStart)), duration: Math.min(defaultDuration, Number(gapDuration)) });
    return;
  }
  if (taskSchedule) {
    openTask(state.tasks.find((task) => task.id === Number(taskSchedule)), { day: state.selected, scheduling: true });
    return;
  }
  if (taskEdit) return openTask(state.tasks.find((task) => task.id === Number(taskEdit)));
  if (taskToggle) return void toggleTask(Number(taskToggle));
  switch (action) {
    case "add": openTask(); break;
    case "calendar":
      $("#calendar-heading").focus({ preventScroll: true });
      $("#calendar").scrollIntoView({ block: "start" });
      break;
    case "today": selectDay(state.today); break;
    case "week-prev": selectDay(shiftDay(state.selected, -7)); break;
    case "week-next": selectDay(shiftDay(state.selected, 7)); break;
    case "month-prev":
    case "month-next":
      state.month = shiftMonth(state.month, action === "month-prev" ? -1 : 1);
      renderCalendar(taskDates(state.tasks));
      break;
    case "clear-date":
      form.elements.day.value = form.elements.time.value = form.elements.duration.value = "";
      syncDurationField();
      break;
    case "close": taskDialog.close(); break;
    case "delete": {
      $("#delete-title").textContent = state.tasks.find((task) => task.id === state.editId)?.title || "";
      formMessage($("#delete-error"));
      deleteDialog.showModal();
      $('[data-action="cancel-delete"]').focus();
      break;
    }
    case "cancel-delete": deleteDialog.close(); break;
    case "confirm-delete": void confirmDelete(); break;
    case "retry": void refresh(); break;
  }
});

setupTheme();

if (standalone) {
  const tasks = sampleTasks(state.today);
  demoMemory = { nextId: tasks.length + 1, tasks };
  try {
    demoStorage = localStorage;
    if (!demoStorage.getItem(demoKey)) writeDemo(demoMemory);
  } catch {
    demoStorage = null;
  }
  $("#zone-label").after(Object.assign(document.createElement("p"), {
    className: "rail-note demo-note",
    textContent: demoStorage ? "Демо · задачи хранятся в этом браузере" : "Демо · данные сохраняются до закрытия вкладки",
  }));
  window.addEventListener("storage", (event) => {
    if (event.key === demoKey) void refresh(true);
  });
} else if (tg?.initData) {
  tg.ready();
  tg.expand();
  tg.onEvent?.("activated", () => { void refresh(true); });
}

render();
void refresh();
if (!standalone) {
  document.addEventListener("visibilitychange", () => {
    if (!document.hidden) void refresh(true);
  });
  setInterval(() => {
    if (!document.hidden && !taskDialog.open) void refresh(true);
  }, 18000);
}
