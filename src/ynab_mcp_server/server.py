import json

from mcp.server.fastmcp import FastMCP
from ynab.models import NewTransaction, SaveScheduledTransaction, SaveTransactionWithIdOrImportId

from .settings import settings
from .tool_models import (
    BulkManageTransactionsInput,
    GetMonthInfoInput,
    ListAccountsInput,
    ListCategoriesInput,
    ListPayeesInput,
    ListTransactionsInput,
    LookupEntityByIdInput,
    LookupPayeeLocationsInput,
    ManageBudgetedAmountInput,
    ManageFinancialOverviewInput,
    ManagePayeesInput,
    ManageScheduledTransactionInput,
    PlanIdInput,
)
from .ynab_client import ynab_client

mcp = FastMCP("ynab-mcp", dependencies=["ynab", "pydantic", "pydantic-settings"])


async def _get_plan_id(arguments: dict) -> str:
    """Gets the plan_id from arguments, settings, or falls back to the default plan."""
    if arguments and "plan_id" in arguments and arguments["plan_id"]:
        return arguments["plan_id"]
    if settings.ynab_default_budget_id:
        return settings.ynab_default_budget_id
    plan = await ynab_client.get_default_plan()
    return plan.id


@mcp.tool()
async def list_plans() -> str:
    """List all available YNAB plans"""
    if settings.ynab_default_budget_id:
        return "Server is running in single-plan mode. Default plan is configured."

    plans = await ynab_client.get_plans()
    if not plans:
        return "No plans found."

    plan_list = "\n".join(f"- {b.name} (ID: {b.id})" for b in plans)
    return f"Here are your available plans:\n{plan_list}"


@mcp.tool()
async def list_accounts(arguments: ListAccountsInput) -> str:
    """List all accounts for a given plan. Useful for getting account IDs for other tools."""
    plan_id = await _get_plan_id(arguments.model_dump())
    accounts = await ynab_client.get_accounts(plan_id=plan_id)

    if not accounts:
        return "No accounts found for this plan."

    account_list = "\n".join(
        f"- {a.name} (ID: {a.id}, Balance: {a.balance / 1000:.2f}, Type: {a.type})"
        for a in accounts
    )
    return f"Here are the accounts for plan {plan_id}:\n{account_list}"


@mcp.tool()
async def list_transactions(arguments: ListTransactionsInput) -> str:
    """List transactions for a specific account or an entire month. Use this to investigate spending patterns."""  # noqa: E501
    plan_id = await _get_plan_id(arguments.model_dump())
    since_date = arguments.since_date
    limit = int(arguments.limit) if arguments.limit else None

    if arguments.account_id:
        transactions = await ynab_client.get_transactions(
            plan_id=plan_id,
            account_id=arguments.account_id,
            since_date=since_date,
            limit=limit,
        )
        header = f"Here are the transactions for account {arguments.account_id}:"
    else:
        transactions = await ynab_client.get_monthly_transactions(
            plan_id=plan_id,
            month=arguments.month,
            limit=limit,
        )
        header = f"Here are the transactions for {arguments.month}:"

    if transactions:
        tx_list = "\n".join(
            f"- {t.date}: {t.payee_name or 'N/A'} | {t.category_name or 'N/A'} | "
            f"{t.amount / 1000:.2f} ({t.id})"
            for t in transactions
        )
        return f"{header}\n{tx_list}"
    return "No transactions found."


@mcp.tool()
async def list_categories(arguments: ListCategoriesInput) -> str:
    """List all categories, groups, and their budgeting details for a given plan."""
    plan_id = await _get_plan_id(arguments.model_dump())
    groups = await ynab_client.get_categories(plan_id=plan_id)

    if not groups:
        return "No categories found for this plan."

    output = []
    for group in groups:
        if group.hidden or group.deleted:
            continue
        output.append(f"\nGroup: {group.name} (ID: {group.id})")
        for cat in group.categories:
            if not cat.hidden and not cat.deleted:
                output.append(
                    f"  - {cat.name} (ID: {cat.id}) | "
                    f"Budgeted: {cat.budgeted / 1000:.2f}, "
                    f"Activity: {cat.activity / 1000:.2f}, "
                    f"Balance: {cat.balance / 1000:.2f}"
                )
    return "\n".join(output)


@mcp.tool()
async def list_payees(arguments: ListPayeesInput) -> str:
    """List all payees for a given plan."""
    plan_id = await _get_plan_id(arguments.model_dump())
    payees = await ynab_client.get_payees(plan_id=plan_id)

    if not payees:
        return "No payees found for this plan."

    payee_list = "\n".join(f"- {p.name} (ID: {p.id})" for p in payees if not p.deleted)
    return f"Here are the payees for plan {plan_id}:\n{payee_list}"


@mcp.tool()
async def manage_payees(arguments: ManagePayeesInput) -> str:
    """Merge multiple payee names into a single name. Use this to clean up payee data."""

    if settings.ynab_read_only:
        return "Write operations are disabled in read-only mode."
    plan_id = await _get_plan_id(arguments.model_dump())

    if arguments.action == "rename":
        if not arguments.name:
            return "Error: 'name' is required for rename action."
        await ynab_client.update_payees(
            plan_id=plan_id, payee_ids=arguments.payee_ids, name=arguments.name
        )
        return f"Successfully renamed {len(arguments.payee_ids)} payees to '{arguments.name}'."
    return f"Unknown action: {arguments.action}"


@mcp.tool()
async def manage_budgeted_amount(arguments: ManageBudgetedAmountInput) -> str:
    """Assign a budgeted amount to a category or move money between categories."""

    if settings.ynab_read_only:
        return "Write operations are disabled in read-only mode."
    plan_id = await _get_plan_id(arguments.model_dump())
    month = arguments.month

    if arguments.action == "assign":
        amount = int(arguments.amount * 1000)
        await ynab_client.assign_budget_amount(plan_id, month, arguments.to_category_id, amount)
        return f"Successfully assigned {amount / 1000:.2f} to category {arguments.to_category_id} for {month}."  # noqa: E501

    elif arguments.action == "move":
        amount = int(arguments.amount * 1000)
        from_cat = await ynab_client.get_month_category(plan_id, month, arguments.from_category_id)
        to_cat = await ynab_client.get_month_category(plan_id, month, arguments.to_category_id)

        new_from_budgeted = from_cat.budgeted - amount
        new_to_budgeted = to_cat.budgeted + amount

        await ynab_client.assign_budget_amount(
            plan_id, month, arguments.from_category_id, new_from_budgeted
        )
        await ynab_client.assign_budget_amount(
            plan_id, month, arguments.to_category_id, new_to_budgeted
        )

        return f"Successfully moved {amount / 1000:.2f} from category {from_cat.name} to {to_cat.name} for {month}."  # noqa: E501
    return f"Unknown action: {arguments.action}"


@mcp.tool()
async def bulk_manage_transactions(arguments: BulkManageTransactionsInput) -> str:
    """Create, update, or delete multiple transactions at once."""

    if settings.ynab_read_only:
        return "Write operations are disabled in read-only mode."
    plan_id = await _get_plan_id(arguments.model_dump())

    if arguments.action == "create":
        txs = []
        for tx in arguments.create_transactions:
            tx_data = {k: v for k, v in tx.model_dump().items() if v is not None}
            tx_data["amount"] = int(tx_data["amount"])
            txs.append(NewTransaction(**tx_data))

        result = await ynab_client.create_transactions(plan_id=plan_id, transactions=txs)

        created_ids = ", ".join(result.transaction_ids)
        duplicate_ids = (
            ", ".join(result.duplicate_import_ids) if result.duplicate_import_ids else ""
        )

        response_text = f"Successfully processed bulk transaction request. Server Knowledge: {result.server_knowledge}\n"  # noqa: E501
        if created_ids:
            response_text += f"Created transaction IDs: {created_ids}\n"
        if duplicate_ids:
            response_text += f"Duplicate import IDs (skipped): {duplicate_ids}\n"

        return response_text.strip()

    elif arguments.action == "update":
        updates = []
        for tx in arguments.update_transactions:
            tx_data = {k: v for k, v in tx.model_dump().items() if v is not None}
            if "amount" in tx_data:
                tx_data["amount"] = int(tx_data["amount"])
            updates.append(SaveTransactionWithIdOrImportId(**tx_data))
        await ynab_client.update_transactions(plan_id=plan_id, transactions=updates)
        return f"Successfully updated {len(arguments.update_transactions)} transactions."

    elif arguments.action == "delete":
        deleted_ids = []
        for tx_id in arguments.delete_transaction_ids:
            await ynab_client.delete_transaction(plan_id=plan_id, transaction_id=tx_id)
            deleted_ids.append(tx_id)
        return f"Successfully deleted {len(deleted_ids)} transactions: {', '.join(deleted_ids)}"

    return f"Unknown action: {arguments.action}"


@mcp.tool()
async def list_scheduled_transactions(arguments: PlanIdInput) -> str:
    """List all upcoming scheduled transactions for a given plan."""
    plan_id = await _get_plan_id(arguments.model_dump())
    transactions = await ynab_client.get_scheduled_transactions(plan_id=plan_id)

    if not transactions:
        return "No scheduled transactions found."

    scheduled_list = "\n".join(
        f"- {t.date}: {t.payee_name or 'N/A'} | "
        f"{t.category_name or 'N/A'} | {t.amount / 1000:.2f} "
        f"(Frequency: {t.frequency})"
        for t in transactions
    )
    return f"Here are the scheduled transactions:\n{scheduled_list}"


@mcp.tool()
async def manage_financial_overview(arguments: ManageFinancialOverviewInput) -> str:
    """Get, update, or refresh a high-level financial overview. This is the best starting point for any analysis."""  # noqa: E501
    if arguments.action == "get":
        overview = ynab_client.notes.load_overview()
        return f"Financial Overview (Last Updated: {overview.get('last_updated', 'Never')}):\n\n{json.dumps(overview, indent=2)}"  # noqa: E501
    elif arguments.action == "update":
        ynab_client.notes.update_overview_section(arguments.section, arguments.data)
        return f"Successfully updated the {arguments.section} section of the financial overview."
    elif arguments.action == "refresh":
        plan_id = await _get_plan_id(arguments.model_dump())
        accounts = await ynab_client.get_accounts(plan_id=plan_id)
        account_balances = {acc.name: acc.balance / 1000 for acc in accounts}
        categories = await ynab_client.get_categories(plan_id=plan_id)
        fixed_bills, discretionary_spending, savings = 0, 0, 0
        for group in categories:
            if "bills" in group.name.lower():
                fixed_bills = sum(cat.budgeted for cat in group.categories if not cat.hidden)
            elif "wants" in group.name.lower() or "spending" in group.name.lower():
                discretionary_spending = sum(
                    cat.budgeted for cat in group.categories if not cat.hidden
                )
            elif "savings" in group.name.lower():
                savings = sum(cat.budgeted for cat in group.categories if not cat.hidden)
        total_budgeted = fixed_bills + discretionary_spending + savings
        savings_rate = (savings / total_budgeted * 100) if total_budgeted > 0 else 0
        overview = ynab_client.notes.load_overview()
        overview["account_balances"] = account_balances
        overview["monthly_overview"] = {
            "fixed_bills": fixed_bills / 1000,
            "discretionary_spending": discretionary_spending / 1000,
            "savings_rate": savings_rate,
        }
        ynab_client.notes.save_overview(overview)
        return "Successfully refreshed the financial overview with latest YNAB data."
    return f"Unknown action: {arguments.action}"


@mcp.tool()
async def manage_scheduled_transaction(arguments: ManageScheduledTransactionInput) -> str:
    """Create, update, or delete a single scheduled (recurring) transaction."""

    if settings.ynab_read_only:
        return "Write operations are disabled in read-only mode."
    plan_id = await _get_plan_id(arguments.model_dump())
    action = arguments.action

    if action == "create":
        transaction_data = {
            k: v for k, v in arguments.transaction_data.model_dump().items() if v is not None
        }
        if "amount" in transaction_data:
            transaction_data["amount"] = int(transaction_data["amount"])

        await ynab_client.create_scheduled_transaction(
            plan_id=plan_id, transaction=SaveScheduledTransaction(**transaction_data)
        )
        return "Successfully created scheduled transaction."
    elif action == "update":
        transaction_data = {
            k: v for k, v in arguments.transaction_data.model_dump().items() if v is not None
        }
        if "amount" in transaction_data:
            transaction_data["amount"] = int(transaction_data["amount"])

        await ynab_client.update_scheduled_transaction(
            plan_id=plan_id,
            transaction_id=arguments.transaction_id,
            transaction=SaveScheduledTransaction(**transaction_data),
        )
        return f"Successfully updated scheduled transaction {arguments.transaction_id}."
    elif action == "delete":
        await ynab_client.delete_scheduled_transaction(
            plan_id=plan_id, transaction_id=arguments.transaction_id
        )
        return f"Successfully deleted scheduled transaction {arguments.transaction_id}."
    return f"Unknown action: {action}"


@mcp.tool()
async def lookup_entity_by_id(arguments: LookupEntityByIdInput) -> str:
    """Look up the name and details of a specific account, category, or payee by its ID."""
    plan_id = await _get_plan_id(arguments.model_dump())

    entity = None
    if arguments.entity_type == "account":
        entity = await ynab_client.get_account_by_id(plan_id, arguments.entity_id)
    elif arguments.entity_type == "category":
        entity = await ynab_client.get_category_by_id(plan_id, arguments.entity_id)
    elif arguments.entity_type == "payee":
        entity = await ynab_client.get_payee_by_id(plan_id, arguments.entity_id)

    if not entity:
        return f"No {arguments.entity_type} found with ID {arguments.entity_id}."

    entity_dict = entity.to_dict()
    return f"Found {arguments.entity_type}:\n{json.dumps(entity_dict, indent=2, default=str)}"


@mcp.tool()
async def get_month_info(arguments: GetMonthInfoInput) -> str:
    """Get detailed plan information for a single month, including age of money and total amounts budgeted, spent, and available."""  # noqa: E501
    plan_id = await _get_plan_id(arguments.model_dump())

    if arguments.month:
        month_detail = await ynab_client.get_plan_month(plan_id, arguments.month)
        result_dict = month_detail.to_dict()
        return f"Details for month {arguments.month}:\n{json.dumps(result_dict, indent=2, default=str)}"  # noqa: E501
    else:
        months = await ynab_client.get_plan_months(plan_id)
        month_list = "\n".join(
            f"- Month: {m.month}, Budgeted: {m.budgeted / 1000:.2f}, Activity: {m.activity / 1000:.2f}, To Be Budgeted: {m.to_be_budgeted / 1000:.2f}"  # noqa: E501
            for m in months
        )
        return f"Available months for plan {plan_id}:\n{month_list}"


@mcp.tool()
async def lookup_payee_locations(arguments: LookupPayeeLocationsInput) -> str:
    """Look up geographic locations associated with a payee."""
    plan_id = await _get_plan_id(arguments.model_dump())
    locations = []

    if arguments.location_id:
        location = await ynab_client.get_payee_location_by_id(plan_id, arguments.location_id)
        locations = [location] if location else []
    elif arguments.payee_id:
        locations = await ynab_client.get_payee_locations_by_payee(plan_id, arguments.payee_id)
    else:
        locations = await ynab_client.get_payee_locations(plan_id)

    if not locations:
        return "No payee locations found."

    locations_dict = [loc.to_dict() for loc in locations]
    return f"Found {len(locations)} payee locations:\n{json.dumps(locations_dict, indent=2, default=str)}"  # noqa: E501


def main():
    mcp.run()


if __name__ == "__main__":
    main()
