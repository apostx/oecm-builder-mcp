# Explanation patterns

Use these as illustrative writing patterns, not mandatory templates or universal facts. The core skill is sufficient for ordinary tasks.

## Behavior or system property

State the phenomenon in meaningful terms; establish the entities and their identity relationships before the sequence. Explain the effect and required conditions. If a concrete setting is only one application, make that scope clear.

Eventual consistency (database example):
"In systems with multiple instances of the same logical database, each instance may hold a copy of the same data. After a write to one instance completes, another instance may still return the old value. In an eventually consistent system, those copies converge if no further writes occur and the required communication and reconciliation take place."

## Preventing duplicate business effects

Reader-approved opening and example:
"Idempotency prevents duplicate effects when the same operation is performed multiple times. For example, an application may resend a payment request because it did not receive a response to the first request. If the payment operation is idempotent, processing the same request again will not charge the customer twice."

Scope: idempotency is a property of the intended effect of an operation, not necessarily a separate protection mechanism. It does not prevent repeated execution or require identical responses; logging and other incidental effects may differ. The payment example illustrates the property, not a universal payment implementation guarantee.

Avoid "same result" without identifying the relevant outcome when a response and a state change could reasonably be confused.

## Replacing or improving an existing process

Reader-approved cross-docking pattern:
"Cross-docking is a logistics method that reduces the need to store goods at a distribution center. In traditional warehousing, incoming goods are stored until they are needed for outgoing shipments. In cross-docking, incoming and outgoing trucks are scheduled around each other so that goods can be transferred between them with little or no storage in between. This reduces storage costs but requires more precise coordination of transportation."

Scope: this describes a typical operation; sorting and short staging may occur, and cost savings depend on circumstances. The key explanation is how coordinating transport reduces the need for inventory storage, not merely that the goods move between vehicles.

## Database table or field

Start with what the data means from a business perspective. Explain its role in the workflow or its connection to other data. Add supported constraints and details. Do not infer business purpose solely from names or foreign keys.

Hypothetical source: each shipment_bid row links an auction to a transport company and records its offered price. The platform compares bids. Multiple bids can refer to an auction.

"Stores the prices that transport companies offer for transport auctions. Each row links one offer to the company that submitted it and the auction it belongs to. The application uses these rows to compare offers for the same auction. An auction can have multiple offers."

Hypothetical source: accepted_at is nullable, set when an operator accepts a shipment request.

"Records when an operator accepted the shipment request. It remains empty until the request is accepted."

## Static concept

Identify what it is or measures and why the distinction matters. Explain relevant relationships without forcing a temporal sequence.

## Procedure

State starting conditions and desired result. Name the object of each action and keep steps in execution order. Explain consequences or important limits at the point they matter.

## Unknown context

If a field is named status_code but the source provides no meanings or usage, say "Stores a status code. The available information does not identify which statuses the code represents or how the application uses it." Do not create a plausible business explanation as a fact.
