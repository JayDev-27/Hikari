use std::collections::VecDeque;
use std::sync::Mutex;

use serde::{Deserialize, Serialize};
use tauri::{Emitter, Runtime, WebviewWindow};

const MAX_PENDING_CONFIRMATIONS: usize = 64;

#[derive(Debug, Clone, Deserialize, Serialize)]
#[serde(rename_all = "camelCase", deny_unknown_fields)]
pub struct ToolConfirmation {
    pub call_id: String,
    pub approved: bool,
    pub via: Option<String>,
}

#[derive(Default)]
pub struct ConfirmRelayState {
    queue: Mutex<VecDeque<ToolConfirmation>>,
}

fn authorized_submitter(label: &str) -> bool {
    label == "confirm"
}

fn authorized_reader(label: &str) -> bool {
    label == "stage"
}

fn enqueue_confirmation(
    queue: &mut VecDeque<ToolConfirmation>,
    confirmation: ToolConfirmation,
) -> Result<(), String> {
    if queue.len() >= MAX_PENDING_CONFIRMATIONS {
        return Err("Confirmation relay queue is full".into());
    }
    queue.push_back(confirmation);
    Ok(())
}

fn drain_confirmations(queue: &mut VecDeque<ToolConfirmation>) -> Vec<ToolConfirmation> {
    queue.drain(..).collect()
}

#[tauri::command]
pub fn submit_tool_confirmation<R: Runtime>(
    window: WebviewWindow<R>,
    state: tauri::State<'_, ConfirmRelayState>,
    confirmation: ToolConfirmation,
) -> Result<(), String> {
    let label = window.label();

    if !authorized_submitter(label) {
        log::warn!("Refused tool.confirm submission from window '{label}'");
        return Err("Only the Confirm window may submit tool confirmations".into());
    }

    if confirmation.call_id.trim().is_empty()
        || confirmation
            .via
            .as_deref()
            .is_some_and(|v| v != "click" && v != "voice")
    {
        log::warn!("Refused malformed tool.confirm from Confirm window");
        return Err("Invalid tool confirmation".into());
    }

    let mut queue = state.queue.lock().map_err(|e| e.to_string())?;

    if let Err(error) = enqueue_confirmation(&mut queue, confirmation) {
        log::warn!("Refused tool.confirm: relay queue is full");
        return Err(error);
    }
    drop(queue);

    // The ping is only a wake-up hint. take_tool_confirmations still checks that
    // the caller is the Stage window before exposing any queued decisions.
    if let Err(error) = window.emit_to("stage", "confirm://decisions-waiting", ()) {
        log::warn!("Could not notify Stage about a pending confirmation: {error}");
    }
    Ok(())
}

#[tauri::command]
pub fn take_tool_confirmations<R: Runtime>(
    window: WebviewWindow<R>,
    state: tauri::State<'_, ConfirmRelayState>,
) -> Result<Vec<ToolConfirmation>, String> {
    let label = window.label();

    if !authorized_reader(label) {
        log::warn!("Refused confirmation queue access from window '{label}'");
        return Err("Only the Stage window may retrieve confirmations".into());
    }

    let mut queue = state.queue.lock().map_err(|e| e.to_string())?;
    Ok(drain_confirmations(&mut queue))
}

#[cfg(test)]
mod tests {
    use super::*;

    fn confirmation(id: &str) -> ToolConfirmation {
        ToolConfirmation {
            call_id: id.into(),
            approved: true,
            via: Some("click".into()),
        }
    }

    #[test]
    fn queue_submit_take_drains_and_enforces_capacity() {
        let mut queue = VecDeque::new();
        enqueue_confirmation(&mut queue, confirmation("one")).unwrap();
        enqueue_confirmation(&mut queue, confirmation("two")).unwrap();

        let taken = drain_confirmations(&mut queue);
        assert_eq!(taken.len(), 2);
        assert_eq!(taken[0].call_id, "one");
        assert_eq!(taken[1].call_id, "two");
        assert!(queue.is_empty());
        assert!(drain_confirmations(&mut queue).is_empty());

        for index in 0..MAX_PENDING_CONFIRMATIONS {
            enqueue_confirmation(&mut queue, confirmation(&index.to_string())).unwrap();
        }
        assert_eq!(queue.len(), MAX_PENDING_CONFIRMATIONS);
        assert!(enqueue_confirmation(&mut queue, confirmation("overflow")).is_err());
        assert_eq!(queue.len(), MAX_PENDING_CONFIRMATIONS);
    }

    #[test]
    fn only_confirm_can_submit() {
        assert!(authorized_submitter("confirm"));
        assert!(!authorized_submitter("stage"));
        assert!(!authorized_submitter("chat"));
        assert!(!authorized_submitter("activity"));
    }

    #[test]
    fn only_stage_can_read() {
        assert!(authorized_reader("stage"));
        assert!(!authorized_reader("confirm"));
        assert!(!authorized_reader("chat"));
    }
}
