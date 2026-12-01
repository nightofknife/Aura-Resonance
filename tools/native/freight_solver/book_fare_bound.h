#pragma once

#include "book_bound.h"
#include "passenger_bound.h"

#include <algorithm>
#include <array>
#include <cstddef>
#include <cstdint>
#include <limits>
#include <new>
#include <tuple>
#include <utility>
#include <vector>

namespace freight_solver {

class BookFareBound {
    using Int = std::int64_t;
    using Size = std::size_t;
    static constexpr Int max_value = std::numeric_limits<Int>::max();
    static constexpr Int min_value = std::numeric_limits<Int>::min();
    static constexpr Size max_rows = 262'144;
    static constexpr Size max_retained_bytes = 128 * 1024 * 1024;

    struct Move {
        int form, from, to;
        Int cost, profit, books;
        auto route() const { return std::tie(form, from, to); }
    };

    static constexpr Int dense_book_band = 2;
    static constexpr Size max_dense_moves = 65'536;
    static constexpr Size max_dense_checkpoints = 96'000'000;

    struct DenseMove {
        int form, from, to;
        Int cost, profit;
    };
    struct DenseWorkLimit {};

    LockedPassengerBound dual_, free_, low_books_;
    Int low_books_limit_ = 0;
    Int price_ = 0;
    Int minimum_debit_ = 0;
    bool no_free_moves_ = false;

    static bool add(Int a, Int b, Int& sum) {
        if ((b > 0 && a > max_value - b) || (b < 0 && a < min_value - b)) return false;
        sum = a + b;
        return true;
    }

    static Int marginal_price(Int profit, Int base, Int debit, Int limit) {
        // The positive difference of two signed profits fits in uint64_t.
        const auto gain = static_cast<std::uint64_t>(profit) - static_cast<std::uint64_t>(base);
        const auto books = static_cast<std::uint64_t>(debit);
        const auto rate = gain / books + (gain % books != 0);
        return static_cast<Int>(std::min(rate, static_cast<std::uint64_t>(limit)));
    }

public:
    bool enabled() const {
        return price_ > 0 || free_.enabled() || no_free_moves_ || low_books_limit_ > 0;
    }

    template<class Edges, class Offers, class Checkpoint>
    void build_dense(int cities, int forms, Int budget, Int minimum_cost, Int book_cap,
                     const Edges& edges, const Offers& offers, Checkpoint checkpoint) try {
        if (cities < 1 || cities > 64 || forms < 2 || forms > 4096 || book_cap <= 0 ||
            minimum_cost <= 0 || budget < minimum_cost || edges.size() > max_rows ||
            offers.empty() || offers.size() > max_rows) return;

        Size work_left = max_dense_checkpoints;
        const auto check = [&] {
            checkpoint();
            if (work_left == 0) throw DenseWorkLimit{};
            --work_left;
        };
        const Int band = std::min(book_cap, dense_book_band);
        Int minimum_debit = 0;
        Size free_moves = 0, band_moves = 0;
        for (const auto& edge : edges) {
            check();
            if (edge.cost > budget) continue;
            if (edge.books < 0 || edge.profit == min_value) return;
            if (edge.books <= band) ++band_moves;
            if (edge.books == 0) {
                ++free_moves;
            } else if (minimum_debit == 0 || edge.books < minimum_debit) {
                minimum_debit = edge.books;
            }
        }
        if (minimum_debit == 0) return;
        minimum_debit_ = minimum_debit;
        no_free_moves_ = free_moves == 0;
        if (free_moves > max_dense_moves) return;

        const auto build_filtered = [&](LockedPassengerBound& table, Int debit_limit,
                                        Size count, Size bytes) {
            std::vector<DenseMove> moves;
            moves.reserve(count);
            for (const auto& edge : edges) {
                check();
                if (edge.cost <= budget && edge.books <= debit_limit)
                    moves.push_back({edge.form, edge.from, edge.to, edge.cost, edge.profit});
            }
            LockedPassengerBound candidate;
            if (!candidate.build(cities, forms, budget, minimum_cost, moves, offers, check, bytes) ||
                candidate.storage_bytes() > bytes) return false;
            table = std::move(candidate);
            return true;
        };

        if (free_moves != 0) build_filtered(free_, 0, free_moves, max_retained_bytes);

        // Any feasible suffix in the band uses edges whose individual debits
        // fit the band. The table relaxes their cumulative book consumption.
        const Size retained = free_.storage_bytes();
        if (minimum_debit <= band && band_moves <= max_dense_moves - free_moves &&
            retained < max_retained_bytes &&
            build_filtered(low_books_, band, band_moves, max_retained_bytes - retained)) {
            low_books_limit_ = band;
        }
    } catch (const DenseWorkLimit&) {
        // Keep any completed table when the shared work allowance is exhausted.
    } catch (const std::bad_alloc&) {
        // Keep any completed table if allocation fails.
    }

    template<class Edges, class Offers, class Checkpoint>
    void build(int cities, int forms, int start_city, Int budget, Int minimum_cost, Int book_cap,
               Int maximum_fare, const Edges& edges, const Offers& offers, const BookBound& freight,
               Checkpoint checkpoint) try {
        if (cities < 1 || cities > 64 || forms < 2 || forms > 4096 || book_cap < 0 ||
            minimum_cost <= 0 || budget < minimum_cost || maximum_fare <= 0 ||
            edges.size() > max_rows || offers.empty() || offers.size() > max_rows) return;

        Int largest_debit = 0;
        Int minimum_debit = 0;
        Int price_limit = book_cap > 0 ? max_value / book_cap : 0;
        int first_form = -1;
        bool multiple_forms = false;
        Size usable = 0, free_moves = 0;
        for (const auto& edge : edges) {
            checkpoint();
            if (edge.cost > budget) continue;
            if (edge.books < 0 || edge.profit == min_value) return;
            largest_debit = std::max(largest_debit, edge.books);
            if (edge.books > book_cap) continue;
            ++usable;
            if (first_form < 0) first_form = edge.form;
            multiple_forms = multiple_forms || edge.form != first_form;
            if (edge.books == 0) {
                ++free_moves;
            } else {
                if (minimum_debit == 0 || edge.books < minimum_debit) minimum_debit = edge.books;
                const Int room = edge.profit < 0 ? max_value + edge.profit : max_value;
                price_limit = std::min(price_limit, room / edge.books);
            }
        }
        if (largest_debit == 0 || book_cap / largest_debit >= budget / minimum_cost ||
            !multiple_forms) return;
        minimum_debit_ = minimum_debit;
        no_free_moves_ = free_moves == 0;

        std::vector<Move> moves;
        moves.reserve(usable);
        for (const auto& edge : edges) {
            checkpoint();
            // Nonnegative debits make this root-level exclusion valid at every state.
            if (edge.cost <= budget && edge.books <= book_cap)
                moves.push_back({edge.form, edge.from, edge.to, edge.cost, edge.profit, edge.books});
        }

        std::vector<Move> adjusted;
        if (minimum_debit_ > 0 && price_limit > 0) {
            Int freight_price = 0;
            if (freight.enabled()) {
                const Int full = freight.upper(start_city, budget, book_cap);
                const Int previous = freight.upper(start_city, budget, book_cap - 1);
                const Int half = freight.upper(start_city, budget, book_cap / 2);
                if (full > previous) freight_price = marginal_price(full, previous, 1, price_limit);
                if (full > half) {
                    freight_price = std::max(freight_price,
                        marginal_price(full, half, book_cap - book_cap / 2, price_limit));
                }
            }

            Int edge_price = 0;
            Int fallback = marginal_price(maximum_fare, 0, minimum_debit_, price_limit);
            {
                std::sort(moves.begin(), moves.end(), [&](const Move& a, const Move& b) {
                    checkpoint();
                    return std::tie(a.form, a.from, a.to, a.cost, a.books) <
                           std::tie(b.form, b.from, b.to, b.cost, b.books);
                });
                std::vector<Int> rates;
                const Move* route = nullptr;
                Int free_profit = min_value;
                for (const auto& move : moves) {
                    checkpoint();
                    if (!route || move.route() != route->route()) {
                        route = &move;
                        free_profit = min_value;
                    }
                    if (move.books == 0) {
                        free_profit = std::max(free_profit, move.profit);
                    } else if (free_profit != min_value) {
                        if (move.profit > free_profit)
                            rates.push_back(marginal_price(move.profit, free_profit, move.books, price_limit));
                    } else if (move.profit > 0) {
                        fallback = std::max(fallback, marginal_price(move.profit, 0, move.books, price_limit));
                    }
                }
                if (!rates.empty()) {
                    auto quartile = rates.begin() + (rates.size() - 1) * 3 / 4;
                    std::nth_element(rates.begin(), quartile, rates.end(), [&](Int a, Int b) {
                        checkpoint();
                        return a < b;
                    });
                    edge_price = *quartile;
                }
            }

            adjusted = moves;
            std::array<Int, 4> tried{};
            Size trial_count = 0;
            Int best_initial = 0;
            const auto trial = [&](Int price) {
                if (std::find(tried.begin(), tried.end(), price) != tried.end()) return;
                tried[trial_count++] = price;
                for (Size i = 0; i < moves.size(); ++i) {
                    checkpoint();
                    adjusted[i].profit = moves[i].profit - price * moves[i].books;
                }
                LockedPassengerBound candidate;
                if (!candidate.build(cities, forms, budget, minimum_cost, adjusted, offers, checkpoint)) return;
                Int gain, initial;
                if (!candidate.continuation(budget, start_city, 0, -1, -1, gain) ||
                    !add(gain, price * book_cap, initial)) return;
                if (price_ == 0 || initial < best_initial || (initial == best_initial && price > price_)) {
                    price_ = price;
                    best_initial = initial;
                    dual_ = std::move(candidate);
                }
            };
            const Int seed = freight_price > 0 ? freight_price : (edge_price > 0 ? edge_price : fallback);
            trial(seed);
            if (edge_price > 0) trial(edge_price);
            const Int pivot = price_ > 0 ? price_ : seed;
            trial(std::max<Int>(1, pivot / 2));
            trial(pivot + std::min(pivot, price_limit - pivot));
        }

        const Size retained = dual_.storage_bytes();
        if (no_free_moves_ || retained >= max_retained_bytes) return;
        adjusted.clear();
        adjusted.reserve(free_moves);
        for (const auto& move : moves) {
            checkpoint();
            if (move.books == 0) adjusted.push_back(move);
        }
        free_.build(cities, forms, budget, minimum_cost, adjusted, offers, checkpoint,
                    max_retained_bytes - retained);
    } catch (const std::bad_alloc&) {
        // The search can use any completed table and its original ceilings.
    }

    Int tighten(Int left, int city, Int spent, int loaded, int form, Int books_left,
                Int score, Int ceiling) const {
        if (books_left < 0) return ceiling;
        if (minimum_debit_ == 0 || books_left < minimum_debit_) {
            if (no_free_moves_) return std::min(ceiling, score);
            if (free_.enabled()) return free_.tighten(left, city, spent, loaded, form, score, ceiling);
        }
        if (books_left > 0 && books_left <= low_books_limit_)
            return low_books_.tighten(left, city, spent, loaded, form, score, ceiling);
        if (price_ == 0 || books_left > max_value / price_) return ceiling;
        Int gain, corrected, total;
        // Each feasible suffix spends at most books_left, so adding the full
        // allowance back to the penalized optimum bounds its original gain.
        if (!dual_.continuation(left, city, spent, loaded, form, gain) ||
            !add(gain, price_ * books_left, corrected) || !add(score, corrected, total)) return ceiling;
        return std::min(ceiling, total);
    }
};

} // namespace freight_solver
