//! Runs against a real gateway. Set CREW_BASE_URL and CREW_OWNER_TOKEN (the
//! owner's Bearer credential; never printed). Without them every test returns
//! at once and says so. Set CREW_LIVE_MODEL to also stream one turn with that
//! model (a `/v1/models` id), which runs, and may charge for, one turn.

use futures_util::StreamExt;
use kiro_crew::{api, types, Crew};

fn crew() -> Option<Crew> {
    let (Ok(base_url), Ok(token)) = (
        std::env::var("CREW_BASE_URL"),
        std::env::var("CREW_OWNER_TOKEN"),
    ) else {
        eprintln!("skipped: set CREW_BASE_URL and CREW_OWNER_TOKEN");
        return None;
    };
    Some(Crew::new(base_url, token).unwrap())
}

#[tokio::test]
async fn read_operations_answer_the_shapes_the_spec_gives() {
    let Some(crew) = crew() else { return };
    let models = api::list_models(&crew, &Default::default()).await.unwrap();
    eprintln!(
        "list_models: {:?}",
        models.data.iter().map(|m| &m.id).collect::<Vec<_>>()
    );
    let info = api::get_info(&crew, &Default::default()).await.unwrap();
    eprintln!("get_info: api_version {:?}", info.api_version);
    let bots = api::list_bots(&crew, &Default::default()).await.unwrap();
    eprintln!("list_bots: {}", bots.data.len());
    let owner_bots = api::list_owner_bots(&crew, &Default::default())
        .await
        .unwrap();
    eprintln!("list_owner_bots: {}", owner_bots.members.len());
    let grants = api::list_owner_grants(&crew, &Default::default())
        .await
        .unwrap();
    eprintln!("list_owner_grants: {}", grants.data.len());
}

#[tokio::test]
async fn a_conversation_is_created_read_and_deleted() {
    let Some(crew) = crew() else { return };
    let body: types::CreateConversationRequest =
        serde_json::from_value(serde_json::json!({"metadata": {"by": "crew-sdk-rust"}})).unwrap();
    let made = api::create_conversation(&crew, &body, &Default::default())
        .await
        .unwrap();
    let read = api::get_conversation(&crew, &made.id, &Default::default())
        .await
        .unwrap();
    assert_eq!(read.id, made.id);
    let gone = api::delete_conversation(&crew, &made.id, &Default::default())
        .await
        .unwrap();
    assert!(gone.deleted);
    eprintln!("conversation {}: created, read, deleted", made.id);
}

#[tokio::test]
async fn no_credential_is_the_typed_401() {
    let Some(crew) = crew() else { return };
    let anonymous = Crew::builder().base_url(crew.base_url()).build().unwrap();
    let error = api::list_models(&anonymous, &Default::default())
        .await
        .unwrap_err();
    let refusal = error.api().expect("a refusal");
    assert_eq!(refusal.status, 401);
    eprintln!("no credential: {} {:?}", refusal.status, refusal.code);
}

#[tokio::test]
async fn one_turn_streams_to_its_end() {
    let Some(crew) = crew() else { return };
    let Ok(model) = std::env::var("CREW_LIVE_MODEL") else {
        eprintln!("skipped: set CREW_LIVE_MODEL to stream one turn");
        return;
    };
    let request: types::CreateResponseRequest = serde_json::from_value(
        serde_json::json!({"model": model, "input": "Say hello in one word."}),
    )
    .unwrap();
    let mut events = crew
        .stream_response(&request, Default::default())
        .await
        .unwrap();
    let (mut kinds, mut text) = (Vec::new(), String::new());
    while let Some(event) = events.next().await {
        let event = event.unwrap();
        if let Some(delta) = &event.delta {
            text.push_str(delta);
        }
        kinds.push(event.type_);
    }
    eprintln!("events: {kinds:?}");
    eprintln!("text: {text:?}");
    assert_eq!(kinds.first().map(String::as_str), Some("response.created"));
    assert_eq!(kinds.last().map(String::as_str), Some("response.completed"));
}
