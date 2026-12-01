#include "numbers.h"
#include "passenger_bound.h"
#include "time_price_bound.h"
#include <array>
#include <exception>
#include <limits>
#include <list>
#include <map>
#include <memory>
#include <new>
#include <queue>
#include <stdexcept>
#include <tuple>
#include <type_traits>
#include <unordered_map>
#include <utility>

#include "book_bound.h"
#include "book_fare_bound.h"

#ifdef _WIN32
#define API extern "C" __declspec(dllexport)
#else
#define API extern "C" __attribute__((visibility("default")))
#endif

namespace {
using Int = int64_t;
using Rows = int (*)(int, int, Int*);
using Progress = int (*)(Int);
using Result = int (*)(Int, const Int*);
struct Interrupted {};

struct Input {
    const Int *config, *edges, *offers;
    const uint32_t* numbers;
    const Int *cities, *fixed;
    Rows rows;
    Progress progress;
    Result result;
};
enum Config { Cities, Forms, StartCity, StartForm, NumEdges, NumOffers, FixedCount, Offset,
              BookBudget, NegotiationBudget, HasGoal, PreferGoalProfit, NeedsRecycling, Width, Buckets, FirstSegmentOnly };

template<class N> struct Edge {
    int form, from, to;
    Int books, negotiations, signature;
    bool buys;
    Int bucket;
    N cost, profit;
};
template<class N> struct Offer {
    int form, from, to;
    Int spent, used;
    N fare;
};
struct State {
    int city, form, loaded, arrivals, position;
    Int spent, limited_books, limited_negotiations;
    bool can_finish;
    auto parts() const {
        return std::tie(city, form, loaded, arrivals, position, spent, limited_books, limited_negotiations, can_finish);
    }
    bool operator==(const State& other) const { return parts() == other.parts(); }
};
struct StateHash {
    size_t operator()(const State& s) const {
        size_t h = 17;
        auto mix = [&h](Int x) { h ^= std::hash<Int>{}(x) + size_t(0x9e3779b9) + (h << 6) + (h >> 2); };
        mix(s.city); mix(s.form); mix(s.loaded); mix(s.arrivals); mix(s.position);
        mix(s.spent); mix(s.limited_books); mix(s.limited_negotiations); mix(s.can_finish);
        return h;
    }
};

class Visits {
    const Int* city_rows;
    int cities;
    std::vector<int> slots;
    bool recycle;
    std::map<std::vector<Int>, int> ids;
    std::vector<std::vector<Int>> counts;
    std::vector<std::vector<int>> successors;
    int intern(std::vector<Int> value) {
        int proposed = static_cast<int>(counts.size());
        auto entry = ids.emplace(value, proposed);
        if (entry.second) {
            counts.push_back(std::move(value));
            successors.emplace_back(cities, -1);
        }
        return entry.first->second;
    }
public:
    int initial, complete;
    Visits(const Int* rows, int n, bool recycling) : city_rows(rows), cities(n), slots(n,-1), recycle(recycling) {
        std::vector<Int> need;
        for (int c = 0; c < cities; ++c) {
            if (rows[3*c+1] > 0) {
                slots[c] = static_cast<int>(need.size());
                need.push_back(rows[3*c+1]);
            }
        }
        if (recycle) need.push_back(1);
        initial = intern(need);
        complete = intern(std::vector<Int>(need.size(), 0));
    }
    int arrive(int old, int city) {
        if (old == complete) return complete;
        if (successors[old][city] >= 0) return successors[old][city];
        auto next = counts[old];
        int slot = slots[city];
        if (slot >= 0 && next[slot] > 0) --next[slot];
        if (recycle && city_rows[3*city+2]) next.back() = 0;
        int id = intern(std::move(next));
        successors[old][city] = id;
        return id;
    }
};

template<class N> struct Label {
    State state{};
    N ticks{}, score{}, ceiling{};
    Int books = 0, negotiations = 0, length = 0, swaps = 0;
    int edge = -1, offer = -1;
    std::shared_ptr<Label> parent;
    const Label* first_end = nullptr;
    bool discarded = false;
};
template<class N> using Ptr = std::shared_ptr<Label<N>>;

template<class N> struct Priority {
    bool operator()(const Ptr<N>& a, const Ptr<N>& b) const {
        if (a->ceiling != b->ceiling) return a->ceiling < b->ceiling;
        if (a->score != b->score) return a->score < b->score;
        return b->ticks < a->ticks;
    }
};

template<class N> class Search {
    using Node = Label<N>;
    using Link = Ptr<N>;
    using Choices = std::vector<std::pair<int,Int>>;
    const Input& in;
    const int nc, nf, width, buckets;
    const bool fixed, closed, goal_mode, plain_target;
    N budget, goal, unit;
    N minimum_cost{}, maximum_freight{}, maximum_fare{};
    std::vector<N> leg_costs;
    Visits visits;
    std::vector<Edge<N>> edges;
    std::vector<Offer<N>> offers;
    std::vector<std::vector<int>> outgoing;
    std::map<std::tuple<int,int,Int>, std::vector<int>> boarding;
    std::map<Int,N> future_fares;
    freight_solver::PassengerBound passenger_bound;
    std::vector<N> thresholds, freight_bounds;
    freight_solver::BookBound book_bound;
    freight_solver::BookFareBound book_fare_bound;
    static constexpr size_t dense_edge_threshold = 65'536;
    static constexpr size_t max_cached_change_rows = 128;
    static constexpr size_t max_cached_change_bytes = 4 * 1024 * 1024;
    struct ChangeRow {
        int key;
        Choices choices;
    };
    using ChangeRows = std::list<ChangeRow>;
    ChangeRows change_rows;
    std::unordered_map<int, typename ChangeRows::iterator> change_index;
    size_t cached_change_bytes = 0;
    // Across fatigue layers only earlier and equally profitable labels can
    // dominate. Fixed routes maximize fatigue and retain their separate layers.
    std::unordered_map<State, std::map<N,std::vector<Link>>, StateHash> fronts;
    std::priority_queue<Link,std::vector<Link>,Priority<N>> pending;
    // Entries share a key only after their entire first segment is known.
    // An unfinished first passenger batch belongs to the null group.
    std::map<const Node*,std::map<N,size_t>> first_bounds;
    Link best, goal_best;
    N maximum{};
    Int operations = 0;
    N latest_departure{};
    std::vector<N> delivery_costs;
    freight_solver::TimePriceBound time_price_bound;
public:
    Int expanded = 0;
    Int peak_pending_labels = 0;
    bool suffix_optimal = true;
    Search(const Input& input) : in(input), nc(int(in.config[Cities])), nf(int(in.config[Forms])),
        width(int(in.config[Width])), buckets(int(in.config[Buckets])), fixed(in.config[FixedCount] > 0),
        closed(fixed && in.fixed[0] == in.fixed[in.config[FixedCount]-1]), goal_mode(in.config[HasGoal] != 0),
        plain_target(goal_mode && !in.config[PreferGoalProfit]), budget(number(0)), goal(number(1)),
        unit(!fixed && buckets ? number(2) : N{}), visits(in.cities,nc,in.config[NeedsRecycling] != 0),
        outgoing(size_t(nf)*nc) {
        load_graph();
        if constexpr (std::is_same_v<N, Int>) {
            if (!fixed) {
                passenger_bound.build(nc, nf, budget, minimum_cost, edges, offers,
                                      in.config[BookBudget], [this] { checkpoint(); });
                // On dense graphs the book/fare dual can increase queue work.
                if (nf > 1 && in.config[BookBudget] >= 0 && edges.size() <= dense_edge_threshold) {
                    const auto initial_fares = future_fares.find(0);
                    if (initial_fares != future_fares.end() && initial_fares->second > 0) {
                        book_fare_bound.build(nc, nf, int(in.config[StartCity]), budget, minimum_cost,
                                              in.config[BookBudget], maximum_fare, edges, offers,
                                              book_bound, [this] { checkpoint(); });
                    }
                } else if (nf > 1 && in.config[BookBudget] > 0) {
                    const auto initial_fares = future_fares.find(0);
                    if (initial_fares != future_fares.end() && initial_fares->second > 0) {
                        book_fare_bound.build_dense(nc, nf, budget, minimum_cost, in.config[BookBudget],
                                                    edges, offers, [this] { checkpoint(); });
                    }
                }
            }
        }
    }
private:
    N number(size_t i) const { return read_number<N>(in.numbers + i*width, width); }
    bool certify_first() const { return in.config[FirstSegmentOnly] && !fixed && !goal_mode; }
    void enqueue(const Link& n) {
        pending.push(n);
        // Discarded labels still occupy heap entries until dequeued.
        peak_pending_labels = std::max(peak_pending_labels, static_cast<Int>(pending.size()));
        if (certify_first()) ++first_bounds[n->first_end][n->ceiling];
    }
    Link dequeue() {
        auto n = pending.top();
        pending.pop();
        if (certify_first()) {
            auto group = first_bounds.find(n->first_end);
            auto bound = group->second.find(n->ceiling);
            if (--bound->second == 0) group->second.erase(bound);
            if (group->second.empty()) first_bounds.erase(group);
        }
        return n;
    }
    bool first_decided() const {
        for (const auto& group : first_bounds) {
            if (group.first != best->first_end && !(group.second.rbegin()->first < best->score)) return false;
        }
        return true;
    }
    void checkpoint() {
        if ((++operations & 8191) == 0 && in.progress(expanded)) throw Interrupted{};
    }
    size_t row(int form, int city) const { return size_t(form)*nc + city; }
    void load_graph() {
        std::vector<std::map<std::pair<int,int>,N>> relaxed(!fixed && buckets ? nc : 0);
        for (Int i = 0; i < in.config[NumEdges]; ++i) {
            checkpoint();
            auto p = in.edges + 8*i;
            Edge<N> e{int(p[0]), int(p[1]), int(p[2]), p[3], p[4], p[5], p[6] != 0, p[7],
                      number(4+2*i), number(5+2*i)};
            if (!(N{} < e.cost)) throw std::invalid_argument("non-positive travel cost");
            if (!(budget < e.cost)) {
                outgoing[row(e.form,e.from)].push_back(int(i));
                if (buckets && (e.bucket < 1 || e.bucket > buckets))
                    throw std::invalid_argument("invalid cost bucket");
                if (!fixed) {
                    if (!(N{} < minimum_cost) || e.cost < minimum_cost) minimum_cost = e.cost;
                    if (buckets) {
                        auto k = std::make_pair(e.to,int(e.bucket));
                        auto& optimistic = relaxed[e.from][k];
                        optimistic = std::max(optimistic,e.profit);
                    } else if (maximum_freight < e.profit) {
                        maximum_freight = e.profit;
                    }
                }
            }
            edges.push_back(std::move(e));
        }
        std::map<Int,std::vector<int>,std::greater<Int>> by_spent;
        for (Int i = 0; i < in.config[NumOffers]; ++i) {
            checkpoint();
            auto p = in.offers + 5*i;
            Offer<N> o{int(p[0]),int(p[1]),int(p[2]),p[3],p[4],number(4+2*in.config[NumEdges]+i)};
            if (o.used <= 0) throw std::invalid_argument("non-positive flyer debit");
            boarding[{o.form,o.from,o.spent}].push_back(int(i));
            if (!fixed) by_spent[o.spent].push_back(int(i));
            offers.push_back(std::move(o));
        }
        if (fixed) return;
        // Relax all boarding-city, formation and delivery restrictions.
        for (auto& group : by_spent) {
            auto& high = future_fares[group.first];
            for (int i : group.second) {
                checkpoint();
                const auto& o = offers[i];
                if (maximum_fare < o.fare) maximum_fare = o.fare;
                auto future = future_fares.find(o.spent+o.used);
                high = std::max(high, future == future_fares.end() ? o.fare : o.fare+future->second);
            }
        }
        if constexpr (std::is_same_v<N, Wide>) {
            if (N{} < minimum_cost && ((!buckets && N{} < maximum_freight) || N{} < maximum_fare)) {
                for (N cost = minimum_cost; ; cost = cost + cost) {
                    leg_costs.push_back(cost);
                    if (budget - cost < cost) break;
                    if (leg_costs.size() == size_t(std::numeric_limits<Int>::digits))
                        throw std::invalid_argument("remaining leg count outside native range");
                }
            }
        }
        if (buckets) {
            thresholds.resize(size_t(buckets)+1);
            freight_bounds.resize((size_t(buckets)+1)*nc);
            for (int k = 1; k <= buckets; ++k) {
                thresholds[k] = thresholds[k-1] + unit;
                for (int c = 0; c < nc; ++c) {
                    auto& high = freight_bounds[size_t(k)*nc+c];
                    for (const auto& r : relaxed[c]) {
                        checkpoint();
                        auto [destination,cost] = r.first;
                        if (cost <= k) high = std::max(high,r.second+freight_bounds[size_t(k-cost)*nc+destination]);
                    }
                }
            }
        }
        if constexpr (std::is_same_v<N, Int>) {
            book_bound = freight_solver::BookBound::build(
                edges, nc, budget, minimum_cost, unit, in.config[BookBudget], [this] {
                    if (in.progress(expanded)) throw Interrupted{};
                });
        }
    }
    // The expansion loop consumes the returned row before another lookup can evict it.
    const Choices& allowed_changes(const Node& node) {
        const bool initial = node.length == 0;
        // The initial callback can return different costs for the same formation.
        const int key = initial ? -1 : node.state.form;
        auto cached = change_index.find(key);
        if (cached != change_index.end()) {
            change_rows.splice(change_rows.begin(), change_rows, cached->second);
            return cached->second->choices;
        }

        std::vector<Int> costs(nf,-1);
        if (in.rows(node.state.form,initial,costs.data())) throw Interrupted{};
        Choices choices;
        for (int f = 0; f < nf; ++f) {
            if (costs[f] >= 0) choices.emplace_back(f,costs[f]);
        }

        change_rows.push_front({key,std::move(choices)});
        change_index.emplace(key,change_rows.begin());
        cached_change_bytes += change_rows.front().choices.capacity() * sizeof(Choices::value_type);
        // Keep the current row even if it alone exceeds the byte limit.
        while (change_rows.size() > 1 && (change_rows.size() > max_cached_change_rows ||
                                          cached_change_bytes > max_cached_change_bytes)) {
            const auto& oldest = change_rows.back();
            cached_change_bytes -= oldest.choices.capacity() * sizeof(Choices::value_type);
            change_index.erase(oldest.key);
            change_rows.pop_back();
        }
        return change_rows.front().choices;
    }
    Int remaining_legs(const N& left) const {
        if constexpr (std::is_same_v<N, Int>) {
            return left / minimum_cost;
        } else {
            // Greedily subtract powers of two times the cheapest movement.
            N remaining = left;
            Int legs = 0;
            for (size_t i = leg_costs.size(); i-- > 0;) {
                if (remaining < leg_costs[i]) continue;
                remaining = remaining - leg_costs[i];
                legs |= Int{1} << i;
            }
            return legs;
        }
    }
    N upper(const Node& node) const {
        if (!(N{} < minimum_cost)) return node.score;
        const N left = budget - node.ticks;
        if (left < minimum_cost) return node.score;
        const auto fare = future_fares.find(node.state.spent);
        const bool bound_fares = fare != future_fares.end() && N{} < fare->second;
        const bool bound_freight = !buckets && N{} < maximum_freight;
        const Int legs = (bound_fares || bound_freight) ? remaining_legs(left) : 0;
        N freight{};
        if (buckets) {
            auto it = std::upper_bound(thresholds.begin(),thresholds.end(),left);
            size_t k = size_t(it-thresholds.begin()-1);
            freight = freight_bounds[k*nc+node.state.city];
        } else if (bound_freight) {
            freight = maximum_freight * legs;
        }
        if constexpr (std::is_same_v<N, Int>) {
            if (book_bound.enabled()) {
                const Int books_left = in.config[BookBudget] - node.books;
                freight = std::min(freight, book_bound.upper(node.state.city, left, books_left));
            }
        }
        N fares{};
        if (bound_fares) {
            // An existing load requires a movement before another offer can board.
            const Int boarding_legs = legs - (node.state.loaded >= 0);
            fares = std::min(fare->second, maximum_fare * boarding_legs);
        }
        const N ceiling = node.score + freight + fares;
        if constexpr (std::is_same_v<N, Int>) {
            Int tightened = passenger_bound.tighten(left, node.state.city, node.state.spent,
                node.state.loaded, node.state.form, node.score, ceiling);
            if (book_fare_bound.enabled()) {
                tightened = book_fare_bound.tighten(left, node.state.city, node.state.spent, node.state.loaded,
                    node.state.form, in.config[BookBudget] - node.books, node.score, tightened);
            }
            if (time_price_bound.enabled()) {
                tightened = time_price_bound.tighten(left, node.state.city, node.state.spent,
                    node.state.loaded, node.state.form, node.score, tightened);
            }
            return tightened;
        } else {
            return ceiling;
        }
    }
    static std::vector<const Node*> path(const Node& last) {
        std::vector<const Node*> items(size_t(last.length));
        for (auto p = &last; p->length; p = p->parent.get()) items[size_t(p->length-1)] = p;
        return items;
    }
    bool tie_less(const Node& a, const Node& b) const {
        auto ta = std::tie(a.books,a.negotiations,a.length), tb = std::tie(b.books,b.negotiations,b.length);
        if (ta != tb) return ta < tb;
        auto x = path(a), y = path(b);
        for (size_t i=0; i<x.size(); ++i)
            if (x[i]->state.city != y[i]->state.city) return x[i]->state.city < y[i]->state.city;
        for (size_t i=0; i<x.size(); ++i) {
            auto sa=edges[x[i]->edge].signature, sb=edges[y[i]->edge].signature;
            if (sa != sb) return sa < sb;
        }
        if (a.swaps != b.swaps) return a.swaps < b.swaps;
        for (size_t i=0; i<x.size(); ++i) {
            auto ta=std::tie(x[i]->edge,x[i]->offer), tb=std::tie(y[i]->edge,y[i]->offer);
            if (ta != tb) return ta < tb;
        }
        return false;
    }
    bool dominates_same_time(const Node& a, const Node& b) const {
        if (a.score < b.score) return false;
        if (!plain_target && b.score < a.score) return true;
        return !tie_less(b,a);
    }
    bool might_improve(const Node& n) const {
        if constexpr (std::is_same_v<N, Int>) {
            if (time_price_bound.enabled() && best && !goal_mode && !certify_first() && n.ceiling == maximum) {
                // An equal-profit finish must arrive by the incumbent's time.
                if (best->ticks < n.ticks) return false;
                if (best->ticks < budget && time_price_bound.tighten(best->ticks - n.ticks, n.state.city,
                    n.state.spent, n.state.loaded, n.state.form, n.score, maximum) < maximum) return false;
            }
        }
        if (!best || !(n.ceiling < maximum)) return true;
        return goal_mode && !(n.ceiling < goal) && (!goal_best || !(goal_best->ticks < n.ticks));
    }
    bool better(const Node& n, const Node& old, bool compare_goal) const {
        if (compare_goal) {
            if (n.ticks != old.ticks) return n.ticks < old.ticks;
            if (!plain_target && n.score != old.score) return old.score < n.score;
        } else {
            if (fixed && n.ticks != old.ticks) return old.ticks < n.ticks;
            if (n.score != old.score) return old.score < n.score;
            if (n.ticks != old.ticks) return n.ticks < old.ticks;
        }
        return tie_less(n,old);
    }
    void insert(Node candidate) {
        auto& history = fronts[candidate.state];
        auto layer = history.lower_bound(candidate.ticks);
        if (!fixed && layer != history.begin()) {
            auto prev = std::prev(layer);
            for (auto& p : prev->second) if (!(p->score < candidate.score)) return;
        }
        if (layer == history.end() || layer->first != candidate.ticks)
            layer = history.emplace_hint(layer,candidate.ticks,std::vector<Link>{});
        auto& equal = layer->second;
        for (auto& p : equal) if (dominates_same_time(*p,candidate)) return;
        auto drop = std::remove_if(equal.begin(),equal.end(),[&](const Link& p) {
            if (!dominates_same_time(candidate,*p)) return false;
            p->discarded = true;
            return true;
        });
        equal.erase(drop,equal.end());
        if (!fixed) {
            for (auto next = std::next(layer); next != history.end();) {
                auto& later = next->second;
                auto end = std::remove_if(later.begin(),later.end(),[&](const Link& p) {
                    if (candidate.score < p->score) return false;
                    p->discarded = true;
                    return true;
                });
                if (end == later.end()) break;
                later.erase(end,later.end());
                if (!later.empty()) break;
                next = history.erase(next);
            }
        }
        auto link = std::make_shared<Node>(std::move(candidate));
        link->first_end = link->parent->first_end;
        if (!link->first_end && link->state.loaded < 0) link->first_end = link.get();
        equal.push_back(link);
        // Register feasible finishes before searching their continuations.
        terminal(link);
        if (fixed ? link->ticks < budget : !(latest_departure < link->ticks)) enqueue(link);
    }
    void prepare_delivery_costs() {
        constexpr int max_delivery_cities = 128;
        if (offers.empty() || nc < 2 || nc > max_delivery_cities) return;

        // Relax formation, itinerary and resource restrictions on travel.
        delivery_costs.resize(size_t(nc)*nc);
        for (const auto& e : edges) {
            checkpoint();
            if (e.from == e.to || budget < e.cost) continue;
            auto& known = delivery_costs[size_t(e.from)*nc+e.to];
            if (!(N{} < known) || e.cost < known) known = e.cost;
        }

        // Off-diagonal zero means no path within the total fatigue budget.
        for (int via = 0; via < nc; ++via) {
            const auto* onward = delivery_costs.data() + size_t(via)*nc;
            for (int from = 0; from < nc; ++from) {
                if (from == via) continue;
                auto* costs = delivery_costs.data() + size_t(from)*nc;
                const auto& approach = costs[via];
                if (!(N{} < approach)) continue;
                checkpoint();
                const N left = budget - approach;
                for (int to = 0; to < nc; ++to) {
                    if (to == from || to == via) continue;
                    const auto& leg = onward[to];
                    if (!(N{} < leg) || left < leg) continue;
                    auto total = approach + leg;
                    auto& known = costs[to];
                    if (!(N{} < known) || total < known) known = std::move(total);
                }
            }
        }
    }
    void expand(const Link& parent, int formation, Int swaps, int offer_id) {
        const auto& n = *parent;
        int loaded = n.state.loaded;
        Int spent = n.state.spent;
        N starting_score = n.score;
        if (offer_id >= 0) {
            const auto& o = offers[offer_id];
            loaded = o.to;
            spent += o.used;
            starting_score = starting_score + o.fare;
        }
        int next_position = n.state.position;
        int fixed_dest = -1;
        if (fixed) {
            if (++next_position >= in.config[FixedCount]) return;
            fixed_dest = int(in.fixed[next_position]);
            if (closed && next_position == in.config[FixedCount]-1) next_position = 0;
        }
        for (int index : outgoing[row(formation,n.state.city)]) {
            checkpoint();
            const auto& e = edges[index];
            if (fixed && e.to != fixed_dest) continue;
            auto ticks = n.ticks+e.cost;
            if (budget < ticks) continue;
            Int books=n.books+e.books, negotiations=n.negotiations+e.negotiations;
            if ((in.config[BookBudget] >= 0 && books > in.config[BookBudget]) ||
                (in.config[NegotiationBudget] >= 0 && negotiations > in.config[NegotiationBudget])) continue;
            const int remaining_load = loaded == e.to ? -1 : loaded;
            if (remaining_load >= 0 && !delivery_costs.empty()) {
                const auto& required = delivery_costs[size_t(e.to)*nc+remaining_load];
                if (!(N{} < required) || budget - ticks < required) continue;
            }
            Node next;
            next.state = {e.to, formation, remaining_load, visits.arrive(n.state.arrivals,e.to),
                          next_position, spent, in.config[BookBudget]<0 ? 0 : books,
                          in.config[NegotiationBudget]<0 ? 0 : negotiations, !fixed || e.buys};
            next.ticks=std::move(ticks); next.score=starting_score+e.profit;
            next.books=books; next.negotiations=negotiations; next.swaps=n.swaps+swaps; next.length=n.length+1;
            next.edge=index; next.offer=offer_id; next.parent=parent;
            if (!fixed) {
                next.ceiling = upper(next);
                if (!might_improve(next)) continue;
            }
            insert(std::move(next));
        }
    }
    void terminal(const Link& n) {
        if (!n->length || n->state.loaded >= 0 || !n->state.can_finish ||
            !in.cities[3*n->state.city] || n->state.arrivals != visits.complete) return;
        if (!(N{} < n->score) && !(goal_mode && goal == N{} && n->score == N{})) return;
        maximum = std::max(maximum,n->score);
        if (!best || better(*n,*best,false)) best=n;
        if (goal_mode && !(n->score < goal) && (!goal_best || better(*n,*goal_best,true))) goal_best=n;
    }
public:
    void run(uint32_t* max_out) {
        if constexpr (std::is_same_v<N, Int>) {
            if (!fixed) {
                const Int book_budget = in.config[BookBudget];
                // The time ceiling can add lookup cost without reducing queue work on dense book-limited graphs.
                const bool dense_with_book_use = edges.size() > dense_edge_threshold && book_budget > 0 &&
                    std::any_of(edges.begin(), edges.end(), [this, book_budget](const auto& edge) {
                        checkpoint();
                        return edge.cost <= budget && edge.books > 0 && edge.books <= book_budget;
                    });
                if (!dense_with_book_use) {
                    // Relaxing book use gives a valid ceiling for every book budget.
                    time_price_bound = freight_solver::TimePriceBound::build(nc, nf, budget, minimum_cost,
                        edges, offers, [this](int city) { return in.cities[3 * city] != 0; },
                        [this] { checkpoint(); });
                }
            }
        }
        auto start = std::make_shared<Node>();
        start->state = {int(in.config[StartCity]),int(in.config[StartForm]),-1,visits.initial,
                        int(in.config[Offset]),0,0,0,!fixed};
        if (!fixed) start->ceiling = upper(*start);
        if (!fixed) latest_departure = budget - minimum_cost;
        prepare_delivery_costs();
        enqueue(start);
        const Node* last_checked = nullptr;
        uint64_t iterations = 0;
        while (!pending.empty()) {
            if (!fixed && !goal_mode && best && pending.top()->ceiling < maximum) break;
            if (certify_first() && best && (last_checked != best.get() || (++iterations % 256) == 0)) {
                last_checked = best.get();
                if (first_decided()) {
                    suffix_optimal = false;
                    break;
                }
            }
            auto n=dequeue();
            checkpoint();
            if (n->discarded) continue;
            if (!fixed && !might_improve(*n)) continue;
            ++expanded;
            if (!(n->ticks < budget)) continue;
            if (n->state.loaded >= 0) {
                expand(n,n->state.form,0,-1);
                continue;
            }
            for (auto [form,swaps] : allowed_changes(*n)) {
                expand(n,form,swaps,-1);
                auto choices=boarding.find({form,n->state.city,n->state.spent});
                if (choices != boarding.end()) for (int i : choices->second) expand(n,form,swaps,i);
            }
        }
        store_number(maximum,max_out,width);
        auto chosen = goal_mode ? goal_best : best;
        std::vector<Int> result;
        if (chosen) {
            for (auto p : path(*chosen)) {
                result.push_back(p->edge); result.push_back(p->offer);
            }
        }
        if (in.result(Int(result.size()/2),result.data())) throw Interrupted{};
    }
};
} // namespace

API int aura_freight_abi() { return 3; }
API int aura_freight_solve(const Int* config, const Int* edges, const Int* offers,
                          const uint32_t* numbers, const Int* cities, const Int* fixed, Rows rows,
                          Progress progress, Result result, uint32_t* max_out, Int* expanded,
                          Int* suffix_optimal, Int* peak_pending_labels) noexcept {
    try {
        if (!config || !numbers || !cities || !rows || !progress || !result || !max_out || !expanded ||
            !suffix_optimal || !peak_pending_labels ||
            config[Width] < 2 || config[Cities] < 1 || config[Forms] < 1) return 2;
        Input in{config,edges,offers,numbers,cities,fixed,rows,progress,result};
        if (config[Width] == 2) {
            Search<int64_t> solver(in);
            solver.run(max_out);
            *expanded=solver.expanded;
            *suffix_optimal=solver.suffix_optimal;
            *peak_pending_labels=solver.peak_pending_labels;
        } else {
            Search<Wide> solver(in);
            solver.run(max_out);
            *expanded=solver.expanded;
            *suffix_optimal=solver.suffix_optimal;
            *peak_pending_labels=solver.peak_pending_labels;
        }
        return 0;
    } catch (const Interrupted&) { return 1; }
      catch (const std::invalid_argument&) { return 2; }
      catch (const std::bad_alloc&) { return 3; }
      catch (...) { return 4; }
}
